"""Download one block range of CoW Protocol settlements (Ethereum) into SQLite. Read-only, public endpoints, no keys.

Usage: python fetch.py cow.db [--blocks 150] [--to BLOCK]
Amounts are uint256, too big for SQLite integers, so they are stored as decimal text and compared exactly.
"""
import argparse
import json
import os
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

RPC = "https://ethereum-rpc.publicnode.com"
API = "https://api.cow.fi/mainnet/api"
SETTLEMENT = "0x9008D19f58AAbD9eD0D60971565AA8510560ab41"
# CoW's shared flash-loan router: any solver may settle through it, and the chain then records the router as the solver.
# It emits the same Settlement(address solver) event itself, naming the solver it acted for.
ROUTER = "0x9da8b48441583a2b93e2ef8213aad0ec0b392c69"
TRADE = "0xa07a543ab8a018198e99ca0184c93fe9050a79400a0a723441f84de1d972cc17"
SETTLED = "0x40338ce1a7c49204f0099533b1e9a7ee0a3d261f84974ab7af36105b8c4e9db4"

SCHEMA = """
DROP TABLE IF EXISTS settlement; DROP TABLE IF EXISTS trade; DROP TABLE IF EXISTS promise;
DROP TABLE IF EXISTS api_order; DROP TABLE IF EXISTS fetch_error;
-- router_for: the solver named by the flash-loan router when the settlement went through it, else NULL.
CREATE TABLE settlement(tx TEXT, log INTEGER, block INTEGER, solver TEXT, router_for TEXT, PRIMARY KEY(tx, log));
CREATE TABLE trade(tx TEXT, log INTEGER, uid TEXT, sell_token TEXT, buy_token TEXT,
                   sell TEXT, buy TEXT, fee TEXT, PRIMARY KEY(tx, log));
-- One row per order in a winning solution. tx is NULL when the API knows no settlement for that solution.
CREATE TABLE promise(tx TEXT, auction INTEGER, deadline INTEGER, solver TEXT, rank INTEGER, uid TEXT,
                     sell_token TEXT, buy_token TEXT, sell TEXT, buy TEXT, PRIMARY KEY(auction, solver, rank, uid));
CREATE TABLE api_order(uid TEXT PRIMARY KEY, kind TEXT, partial INTEGER, status TEXT, limit_sell TEXT, limit_buy TEXT,
                       signed_fee TEXT, exec_sell TEXT, exec_buy TEXT);
CREATE TABLE fetch_error(tx TEXT, what TEXT, error TEXT);
"""

_lock, _next = threading.Lock(), [0.0]


def get(url, body=None, tries=4):
    """JSON request, at most 8 per second across all threads, with retries for rate limits and network errors."""
    for attempt in range(tries):
        with _lock:
            wait = max(0.0, _next[0] - time.monotonic())
            _next[0] = max(_next[0], time.monotonic()) + 1 / 8
        time.sleep(wait)
        req = urllib.request.Request(url, data=json.dumps(body).encode() if body else None,
                                     headers={"User-Agent": "cow-settlement-check", "Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code not in (429, 500, 502, 503, 504) or attempt == tries - 1:
                raise
        except (urllib.error.URLError, TimeoutError):
            if attempt == tries - 1:
                raise
        time.sleep(2 ** attempt)


def rpc(method, params):
    out = get(RPC, {"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
    if "error" in out:
        raise RuntimeError(out["error"])
    return out["result"]


def decode_trade(data):
    """Trade(owner indexed, sellToken, buyToken, sellAmount, buyAmount, feeAmount, bytes orderUid)."""
    h = data[2:]
    word = [h[i * 64:(i + 1) * 64] for i in range(7)]
    if int(word[5], 16) != 192 or int(word[6], 16) != 56:
        raise ValueError("unexpected Trade event layout")
    return ("0x" + h[7 * 64:7 * 64 + 112], "0x" + word[0][24:], "0x" + word[1][24:],
            str(int(word[2], 16)), str(int(word[3], 16)), str(int(word[4], 16)))


def fetch_tx(tx):
    promises, orders, errors = [], [], []
    try:
        c = get(f"{API}/v2/solver_competition/by_tx_hash/{tx}")
        for s in c["solutions"]:
            if s["isWinner"]:
                stx = (s.get("txHash") or "").lower() or None
                promises += [(stx, c["auctionId"], c["auctionDeadlineBlock"], s["solverAddress"].lower(), s["ranking"], o["id"].lower(),
                              o["sellToken"].lower(), o["buyToken"].lower(), o["sellAmount"], o["buyAmount"])
                             for o in s["orders"]]
    except Exception as e:
        errors.append((tx, "competition", str(e)))
    try:
        for o in get(f"{API}/v1/transactions/{tx}/orders"):
            orders.append((o["uid"].lower(), o["kind"], int(o["partiallyFillable"]), o["status"], o["sellAmount"], o["buyAmount"],
                           o["feeAmount"], o["executedSellAmount"], o["executedBuyAmount"]))
    except Exception as e:
        errors.append((tx, "orders", str(e)))
    return promises, orders, errors


def main():
    a = argparse.ArgumentParser()
    a.add_argument("db"); a.add_argument("--blocks", type=int, default=150); a.add_argument("--to", type=int)
    a = a.parse_args()
    # Stay ~100 blocks behind the head so a reorg cannot change the result.
    end = a.to or int(rpc("eth_blockNumber", []), 16) - 100
    logs = rpc("eth_getLogs", [{"address": [SETTLEMENT, ROUTER], "fromBlock": hex(end - a.blocks + 1), "toBlock": hex(end),
                                "topics": [[TRADE, SETTLED]]}])
    part = a.db + ".part"  # an incomplete download never replaces a good file
    db = sqlite3.connect(part)
    db.executescript(SCHEMA)
    routed = {}
    for x in logs:
        tx, i = x["transactionHash"].lower(), int(x["logIndex"], 16)
        if x["address"].lower() == ROUTER:
            routed.setdefault(tx, []).append("0x" + x["topics"][1][26:])
        elif x["topics"][0] == SETTLED:
            db.execute("INSERT INTO settlement(tx, log, block, solver) VALUES(?,?,?,?)", (tx, i, int(x["blockNumber"], 16), "0x" + x["topics"][1][26:]))
        else:
            db.execute("INSERT INTO trade VALUES(?,?,?,?,?,?,?,?)", (tx, i, *decode_trade(x["data"])))
    for tx, solvers in routed.items():
        if len(solvers) == 1:  # with more than one, which settlement belongs to whom is unknown: leave it to fail the check
            db.execute("UPDATE settlement SET router_for=? WHERE tx=? AND solver=?", (solvers[0], tx, ROUTER))
    txs = [r[0] for r in db.execute("SELECT DISTINCT tx FROM settlement")]
    with ThreadPoolExecutor(8) as pool:
        for p, o, e in pool.map(fetch_tx, txs):
            db.executemany("INSERT OR REPLACE INTO promise VALUES(?,?,?,?,?,?,?,?,?,?)", p)
            db.executemany("INSERT OR REPLACE INTO api_order VALUES(?,?,?,?,?,?,?,?,?)", o)
            db.executemany("INSERT INTO fetch_error VALUES(?,?,?)", e)
    db.commit()
    failed = db.execute("SELECT count(*) FROM fetch_error").fetchone()[0]
    print(f"blocks {end - a.blocks + 1}-{end}: " + ", ".join(
        f"{t} {db.execute(f'SELECT count(*) FROM {t}').fetchone()[0]}" for t in ("settlement", "trade", "promise", "api_order", "fetch_error")))
    db.close()
    if failed:
        sys.exit(f"{failed} requests failed: {a.db} was not written, the incomplete data is in {part}")
    os.replace(part, a.db)


if __name__ == "__main__":
    main()
