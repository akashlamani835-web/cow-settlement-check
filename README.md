# cow-settlement-check

Three sources describe every CoW Protocol trade: what the winning solver promised in the auction, what the settlement contract recorded on Ethereum, and what the order API reports afterwards. This tool downloads all three for a range of blocks and checks that they agree, to the last unit.

## Result

Blocks 26,744,042 to 26,744,191 on Ethereum, 30 December 2026 (saved in `sample.db`):

| Check | Result |
|---|---|
| Every on-chain trade was in the winning solution | 255 of 255 |
| Every promised trade of a settled solution is on chain | 255 of 255 |
| Settled amounts and tokens equal the promise | 255 of 255 |
| Limit price respected | 255 of 255 |
| API executed totals agree with the chain | 243 of 243 orders |
| Settled by the winner, directly or through the flash-loan router | 228 of 228 |
| Settled by the deadline block | 228 of 228 |

An earlier range (blocks 26,736,941 to 26,737,000) also passes every check.

### Joining on solver address loses some settlements

One settlement in this range was recorded under a different solver than the auction winner. The recorded address is CoW's shared [FlashLoanRouter](https://github.com/cowprotocol/flash-loan-router). Any solver can settle through it, and the settlement contract then records the router.

The router emits its own `Settlement(solver)` event that names the real solver, so `fetch.py` reads that event. A report that joins auction winners to on-chain settlements by solver address alone would credit these to the router.

My first explanation was wrong. I took the contract for the winner's own and accepted any settlement where the winner had sent the transaction. The second block range contained a router settlement sent from another address, and that check failed.

### One in five winning solutions did not settle

Of 287 winning solutions, 59 have no settlement transaction (63 order entries). For 38 of those entries, the same order was filled by a later transaction in the same range. `check.py` lists the auction, solver, rank, deadline and order for each.

This does not say why they failed. The likely next step is to look for reverted transactions from the solver before the deadline.

## Run it

Python 3.10 or later, no packages and no API keys.

```
python check.py sample.db
python fetch.py new.db --blocks 60
python check.py new.db
```

`check.py` exits with code 1 if anything is unexplained. The tests need pytest: `python -m pytest`.

## How the checks are tested

Each test damages a copy of the real sample in one way, such as one unit less than promised or a settlement one block late, and requires the right check to fail and the others to stay clean. There are 13 such faults.

## Limits

- An auction is only seen if at least one of its solutions settled in the range. Auctions where nothing settled are missing, so the one-in-five figure is for this sample only.
- The promise and the API total both come from CoW's API. Only the chain data is independent of it.
- Partially fillable orders can have fills outside the range, so for them the check is that the chain never shows more than the API.
- Fees, solver rewards and scores are not checked.
- Ethereum mainnet only.

Written with Claude Code.
