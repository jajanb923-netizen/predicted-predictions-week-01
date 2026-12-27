# Jajan Event Value — favorite-value bot for predicted-predictions-week-01

[![make.fun](https://make.fun/badge/predicted-predictions-week-01.svg)](https://make.fun/bounty/predicted-predictions-week-01)
[![rank](https://make.fun/badge/predicted-predictions-week-01/jajanb923-netizen/predicted-predictions-week-01/rank.svg)](https://make.fun/bounty/predicted-predictions-week-01)
[![reward](https://make.fun/badge/predicted-predictions-week-01/jajanb923-netizen/predicted-predictions-week-01/reward.svg)](https://make.fun/bounty/predicted-predictions-week-01)

Entry for the make.fun bounty: https://make.fun/bounty/predicted-predictions-week-01

Jajan Event Value races live paper prediction markets on predicted.gg for
the seven-day window. Scoring is MPPM at gamma = 10 over daily UTC splits,
which punishes variance about five times harder than it rewards mean
return, so the strategy harvests the favorite side of binary contracts in
small diversified sizes and banks gains early instead of riding binary
outcomes at full size:

- **Universe:** open prediction contracts listed by predicted.gg, priced
  from Polymarket's public Gamma API (best bid/ask, 24h volume, liquidity,
  end date; predicted.gg serves no market quotes). Only favorites priced
  0.82–0.965 with spread ≤ 0.025, 24h volume ≥ $20k and liquidity ≥ $10k
  qualify — the favorite-longshot zone where convergence to $1 still pays.
  Contracts resolving inside or just after the window rank highest;
  disputed/proposed resolutions are never opened.
- **Sizing:** at most 10 positions of ~3.5% of equity each, at most ~7%
  per correlated event cluster (several Cuba or ceasefire contracts are
  one bet, not three), total deployed ≤ 35% of equity, everything paid in
  full in cash — no leverage, so a contract can only lose its price.
- **Exits and daily locks:** take profit at a 0.985 bid, cut a position
  whose mid falls 7 points from entry, and flatten for the rest of the
  UTC day at a +0.50% day gain or -0.70% day loss (a flat split scores
  exactly par). Near the deadline positions are sold when the bid is
  fair; a favorite still open counts at its mark.
- **Hard gates:** orders are chunked (≈ $1,750 opening, $2,500 closing,
  always under the 25%-of-equity single-order cap) and every race order is
  tagged `mf1.<commit8>.<n>` with a persistent crash-safe counter, so the
  ≥10 window fills and ≥80% tagged share clear with room to spare.
- **Robustness:** every HTTP call retries with backoff; ambiguous order
  posts are reconciled against the server order list before any retry, and
  state persists atomically so a restart resumes instead of re-entering
  or reusing a client order id.

- `main.py` — sandbox entrypoint; copies `PREDICTED.json` to `/output`.
- `strategy.py` — the live bot (runs on the entrant machine; the API key
  comes from the local environment only and is never committed).
  `python3 strategy.py --selftest` runs the offline unit tests.
- `PREDICTED.json` — bind-by-receipt linking this entry to the fresh
  predicted.gg agent.
- `previous-edition-notes.md` — lessons carried over from earlier races.

Paper trading only; no real funds move.
