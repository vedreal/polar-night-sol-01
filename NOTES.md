# Notes: design, simulation, tuning

## Scoring assumptions

Brief: house hourly Solana bars template (`bars-replay/v1`), paper Net PnL
ranked best-first, only bots beating buy-and-hold place, top five share $2.
The bot therefore optimises for (a) beating equal-weight buy-and-hold and
(b) upside concentration when the tape rises, in that order. It reads every
cap/fee from `hello` (weight cap, max positions, max orders, min notional,
warm-up length) and assumes nothing about universe size: it also runs on a
single-symbol universe and on bars without high/low fields (both smoke
tested).

## Strategy summary

- Score: 3/6/12/24h log returns / (hourly vol x sqrt(horizon)), EMA(8/21)
  trend term, close-location term when h/l exist, penalty for >3-sigma
  blow-off hours, small bonus for capitulation inside an uptrend.
- Exposure dial from breadth + median score: 100% when the median score is
  positive, >=90% while it is above -0.35, cut to 50%/25% only on a deeply
  negative median. Lagging a rally is the expensive error vs a
  fully-invested baseline; cash only pays in a broad decline.
- Top 4 names, sqrt-inverse-vol weights tilted by score, capped at 98% of
  the weight cap. Full inverse-vol starved the high-beta names that carry
  rallies in simulation.
- Liquidity: each buy is shrunk via `state.impact_bps()` so modelled pool
  impact stays near 45bp; skipped if the shrunk size is trivial.
- Rotation every 8 bars, hysteresis as a swap (challenger must beat the
  incumbent by 0.70 score), 12-bar minimum hold, 8-bar re-entry bench,
  70% scale-in with the rest at the next rebalance, sell proceeds spent
  the following bar.
- Exits every bar: vol-scaled hard stop (4.5x hourly vol, clamped
  3.5-9%), vol-scaled trailing stop (5.5x, clamped 4.5-11%), profit-lock
  half-trim above +9% when momentum fades (18-bar cooldown), portfolio
  drawdown brake halving the dial after -10% from peak equity.
- Cold start without warm-up: 65% equal-weight across the deepest pools,
  rotated into shape as history arrives. Trade-count guard at bars
  36/48/60 keeps clear of a minimum-trades guardrail.

## Local simulation

Synthetic harness approximation: 7 symbols, $10,000, 72 scored hourly bars,
fills at next bar's open, 10bp fee, 5bp slippage, constant-product impact
off per-symbol pool depth (1-2 hops), 25% weight cap, flatten at final
close. Six return regimes (persistent-drift momentum, random walk, up,
down, choppy, mean-reverting) with correlated factor + idiosyncratic
drift, vol clustering and jumps; warm-up 0 and 24 bars; 100 paths per
cell (1,200 paths total) for the final parameters.

Final parameters, mean PnL difference vs equal-weight buy-and-hold:

| Regime | warm 0: beat / mean diff | warm 24: beat / mean diff |
|---|---|---|
| momentum | 56% / +$92 | 58% / +$70 |
| random walk | 50% / +$23 | 57% / +$127 |
| up | 34% / -$121 | 31% / -$191 |
| down | 76% / +$468 | 87% / +$568 |
| choppy | 42% / -$39 | 42% / -$53 |
| mean-reverting | 31% / -$127 | 30% / -$172 |

Overall: +$54 mean diff on $10,000, beats buy-and-hold on 50% of paths,
~29-41 trades per 72h window, worst-path max drawdown 9.8-16.5% per cell.

Honest reading: the edge is regime-shaped. It wins where momentum
persists or the tape falls (cash + concentration), and it lags in a broad
uniform rally (buy-and-hold owns every winner; any rotation/cash drags)
and in mean-reverting tape (momentum entries get faded). Tuning that
fixed the up-regime (full exposure, top-5) cost more in the down-regime
than it gained, so the shipped parameters favour the qualifying side:
beat buy-and-hold first, rank second.

## Tuning log (same 720-path grid, mean diff vs buy-and-hold)

- Rotation 4 bars: churn, worse. 12 bars: too slow. 8 bars: best.
- Swap margin 0.35 -> 0.70: fewer near-tie swaps, better.
- Top-5 instead of top-4: roughly neutral mean, lower upside.
- Scale-in 85% vs 70%: worse (less confirmation before full size).
- Wider stops (7x/8x vol): worse (gave back more before exiting).
- Aggressive exposure dial (above) vs breadth-only dial: similar mean,
  much better up-regime, slightly worse down-regime; kept.

## Protocol smoke tests

- 7 symbols, 24 warm-up + 72 bars: 96 replies, byte-identical across two
  runs (deterministic, no clock/randomness).
- 0 warm-up, single-symbol universe, and bars without h/l: all produce
  valid replies every bar; first tradable bar already trades when warm-up
  history exists.
