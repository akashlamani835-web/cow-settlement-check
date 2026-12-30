"""Each test damages a copy of the real sample in one way and expects exactly the right check to notice."""
import sqlite3
from pathlib import Path

import pytest

import check
import fetch

SAMPLE = Path(__file__).with_name("sample.db")


@pytest.fixture
def db():
    mem = sqlite3.connect(":memory:")
    src = sqlite3.connect(SAMPLE)
    src.backup(mem)
    src.close()
    return mem


def failing(db):
    return {name for name, (n, bad) in check.run(db).items() if bad}


def test_real_sample_is_clean(db):
    result = check.run(db)
    assert failing(db) == set()
    assert all(n > 200 for n, _ in result.values())


AMOUNT = "settled amounts and tokens equal the promise, to the last unit"
API = "API executed totals agree with the chain"
WINNER = "settled by the winner, directly or through the flash-loan router"
FULL = "(SELECT min(uid) FROM api_order WHERE partial=0 AND status='fulfilled' AND kind='sell')"

FAULTS = [
    ("one unit less than promised", f"UPDATE promise SET buy=CAST(CAST(buy AS INTEGER)+1 AS TEXT) WHERE tx IS NOT NULL AND uid={FULL}", {AMOUNT}),
    ("other token than promised", f"UPDATE promise SET buy_token='0x00' WHERE tx IS NOT NULL AND uid={FULL}", {AMOUNT}),
    ("trade nobody promised", f"DELETE FROM promise WHERE uid={FULL}", None),
    ("promised trade missing on chain", f"DELETE FROM trade WHERE uid={FULL}", {"every promised trade of a settled solution is on chain"}),
    ("limit price broken", f"UPDATE api_order SET limit_buy=limit_buy||'0' WHERE uid={FULL}", {"limit price respected"}),
    ("API total too low", f"UPDATE api_order SET exec_sell='1' WHERE uid={FULL}", {API}),
    ("partial order: chain above API", "UPDATE api_order SET exec_buy='0' WHERE uid=(SELECT min(uid) FROM api_order JOIN trade USING(uid) WHERE partial=1)", {API}),
    ("order unknown to the API", f"DELETE FROM api_order WHERE uid={FULL}", {API, "limit price respected"}),
    ("settled by a stranger", f"UPDATE settlement SET solver='0xbad' WHERE tx=(SELECT tx FROM trade WHERE uid={FULL})", {WINNER}),
    ("router acted for a stranger", "UPDATE settlement SET router_for='0xbad' WHERE router_for IS NOT NULL", {WINNER}),
    ("router names nobody", "UPDATE settlement SET router_for=NULL WHERE router_for IS NOT NULL", {WINNER}),
    ("one block late", "UPDATE settlement SET block=(SELECT deadline+1 FROM promise p WHERE p.tx=settlement.tx) WHERE tx=(SELECT min(tx) FROM settlement)", {"settled by the deadline block"}),
    ("failed download", "INSERT INTO fetch_error VALUES('0x1','orders','timeout')", {"every request succeeded"}),
]


@pytest.mark.parametrize("sql,expected", [f[1:] for f in FAULTS], ids=[f[0] for f in FAULTS])
def test_planted_fault_is_caught(db, sql, expected):
    assert db.execute(sql).rowcount >= 1, "the fault was not planted"
    if expected is None:  # an unpromised trade also has no winner and no deadline
        expected = {"every on-chain trade was in the winning solution", WINNER, "settled by the deadline block"}
    assert failing(db) == expected


def test_flash_loan_router_settlement_is_credited_to_the_real_solver(db):
    (tx, winner, on_chain), = check.routed(db)
    assert tx.startswith("0xe6942080") and winner.startswith("0xd90acdda") and on_chain.startswith("0x9da8b484")


def test_unsettled_winners_are_not_in_the_chain_sample(db):
    un = check.unsettled(db)
    assert un
    for auction, solver, *_ in un:
        assert not db.execute("SELECT 1 FROM promise p JOIN trade t ON t.tx=p.tx AND t.uid=p.uid WHERE p.auction=? AND p.solver=? AND p.tx IS NULL",
                              (auction, solver)).fetchone()


def test_decode_trade():
    w = lambda n: f"{n:064x}"
    uid = "ab" * 56
    data = "0x" + w(0x11) + w(0x22) + w(2**200) + w(7) + w(0) + w(192) + w(56) + uid + "0" * 16
    assert fetch.decode_trade(data) == ("0x" + uid, f"0x{0x11:040x}", f"0x{0x22:040x}", str(2**200), "7", "0")
    with pytest.raises(ValueError):
        fetch.decode_trade(data.replace(w(56), w(57)))
