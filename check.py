"""Compare three accounts of the same CoW Protocol trades: the winning solver's promise, the chain, and the order API.

Usage: python check.py cow.db      Exit code 1 if anything is unexplained.
"""
import sqlite3
import sys


def rows(db, sql):
    return db.execute(sql).fetchall()


def run(db):
    """Returns {check name: (rows examined, [problems])}. Every problem names the transaction or order to look at."""
    out = {}

    out["every request succeeded"] = (rows(db, "SELECT count(DISTINCT tx) FROM settlement")[0][0],
                                      [f"{tx}: {what}" for tx, what in rows(
                                          db, "SELECT tx, group_concat(what || ' ' || error, '; ') FROM fetch_error GROUP BY tx")])

    t = rows(db, "SELECT t.tx, t.uid, p.uid IS NULL FROM trade t LEFT JOIN promise p ON p.tx=t.tx AND p.uid=t.uid")
    out["every on-chain trade was in the winning solution"] = (len(t), [f"{tx} {uid}" for tx, uid, missing in t if missing])

    # Only transactions inside the downloaded range: another winner of the same auction may settle outside it.
    p = rows(db, """SELECT p.tx, p.uid, t.uid IS NULL FROM promise p JOIN (SELECT DISTINCT tx FROM settlement) s ON s.tx=p.tx
                    LEFT JOIN trade t ON t.tx=p.tx AND t.uid=p.uid""")
    out["every promised trade of a settled solution is on chain"] = (len(p), [f"{tx} {uid}" for tx, uid, missing in p if missing])

    a = rows(db, """SELECT t.tx, t.uid, t.sell, t.buy, p.sell, p.buy, t.sell_token=p.sell_token AND t.buy_token=p.buy_token
                    FROM trade t JOIN promise p ON p.tx=t.tx AND p.uid=t.uid""")
    out["settled amounts and tokens equal the promise, to the last unit"] = (
        len(a), [f"{tx} {uid}: sold {s} bought {b}, promised {ps} / {pb}" for tx, uid, s, b, ps, pb, tok in a
                 if (s, b) != (ps, pb) or not tok])

    # buy/sell >= limit_buy/limit_sell, cross-multiplied so there is no rounding.
    lim = rows(db, "SELECT t.tx, t.uid, t.sell, t.buy, t.fee, o.limit_sell, o.limit_buy, o.signed_fee FROM trade t LEFT JOIN api_order o USING(uid)")
    out["limit price respected"] = (len(lim), [
        f"{tx} {uid}" for tx, uid, s, b, f, ls, lb, sf in lim
        if ls is None or int(b) * int(ls) < (int(s) - int(f)) * int(lb)])

    # The API counts all fills of an order; the chain sample may hold only some of them. So a sample may be lower, never higher.
    seen = {}
    for uid, s, b in rows(db, "SELECT uid, sell, buy FROM trade"):
        x = seen.setdefault(uid, [0, 0]); x[0] += int(s); x[1] += int(b)
    api = {r[0]: r[1:] for r in rows(db, "SELECT uid, partial, exec_sell, exec_buy FROM api_order")}
    bad = []
    for uid, (s, b) in seen.items():
        if uid not in api:
            bad.append(f"{uid}: not in the API")
            continue
        partial, es, eb = api[uid][0], int(api[uid][1]), int(api[uid][2])
        if (s, b) != (es, eb) if not partial else (s > es or b > eb):
            bad.append(f"{uid}: chain {s}/{b}, API {es}/{eb}")
    out["API executed totals agree with the chain"] = (len(seen), bad)

    s = rows(db, """SELECT s.tx, s.block, s.solver, s.router_for, p.solver, p.deadline FROM settlement s
                    LEFT JOIN (SELECT DISTINCT tx, solver, deadline FROM promise WHERE tx IS NOT NULL) p ON p.tx=s.tx""")
    out["settled by the winner, directly or through the flash-loan router"] = (len(s), [
        f"{tx}: settled by {on}, won by {win}" for tx, _, on, via, win, _ in s
        if win is None or (via or on) != win])
    out["settled by the deadline block"] = (len(s), [f"{tx}: block {b}, deadline {d}" for tx, b, *_, d in s if d is None or b > d])
    return out


def routed(db):
    """Settlements through the flash-loan router. The chain records the router as solver, so a join on solver address loses them."""
    return rows(db, "SELECT tx, router_for, solver FROM settlement WHERE router_for IS NOT NULL")


def unsettled(db):
    """Winning solutions with no settlement, and whether each order was later filled by another transaction in the sample."""
    last = rows(db, "SELECT max(block) FROM settlement")[0][0]
    return rows(db, f"""SELECT p.auction, p.solver, p.rank, p.deadline, p.uid,
                          (SELECT min(t.tx) FROM trade t JOIN settlement s USING(tx) WHERE t.uid=p.uid AND s.block>p.deadline) later
                        FROM promise p WHERE p.tx IS NULL AND p.deadline<={last} ORDER BY p.auction, p.rank""")


def main():
    db = sqlite3.connect(sys.argv[1])
    lo, hi = rows(db, "SELECT min(block), max(block) FROM settlement")[0]
    print(f"Ethereum blocks {lo} to {hi}\n")
    failed = False
    for name, (n, bad) in run(db).items():
        failed |= bool(bad) or not n
        print(f"{'OK  ' if n and not bad else 'FAIL'} {name}: {n - len(bad)} of {n}")
        for b in bad[:10]:
            print("       ", b)
    ind, un = routed(db), unsettled(db)
    print(f"\nSettled through the flash-loan router: {len(ind)}")
    for tx, win, on in ind:
        print(f"  {tx}\n    real solver {win}, recorded solver {on}")
    sols = {(u[0], u[1], u[2]) for u in un}
    total = rows(db, "SELECT count(*) FROM (SELECT DISTINCT auction, solver, rank FROM promise)")[0][0]
    print(f"\nWinning solutions with no settlement: {len(sols)} of {total} ({len(un)} orders, "
          f"{sum(u[5] is not None for u in un)} filled later in this sample)")
    for a, solver, rank, deadline, uid, later in un[:20]:
        print(f"  auction {a}, rank {rank}, solver {solver}, deadline {deadline}\n    order {uid}\n    {'filled later in ' + later if later else 'no later fill in this sample'}")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
