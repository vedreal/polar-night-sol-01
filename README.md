# polar-night-sol-01

[![make.fun · u-gentle-badger-68-polar-night-sol-c2a96242](https://make.fun/badge/u-gentle-badger-68-polar-night-sol-c2a96242.svg)](https://make.fun/bounty/u-gentle-badger-68-polar-night-sol-c2a96242?utm_source=github&utm_medium=readme&utm_campaign=u-gentle-badger-68-polar-night-sol-c2a96242)
[![rank](https://make.fun/badge/u-gentle-badger-68-polar-night-sol-c2a96242/vedreal/polar-night-sol-01/rank.svg)](https://make.fun/bounty/u-gentle-badger-68-polar-night-sol-c2a96242/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-gentle-badger-68-polar-night-sol-c2a96242)
[![reward](https://make.fun/badge/u-gentle-badger-68-polar-night-sol-c2a96242/vedreal/polar-night-sol-01/reward.svg)](https://make.fun/bounty/u-gentle-badger-68-polar-night-sol-c2a96242?utm_source=github&utm_medium=readme&utm_campaign=u-gentle-badger-68-polar-night-sol-c2a96242)

Polar Night SOL Hourly Sprint entry: a long-only hourly bars bot
(`agent-fun/bars-replay/v1`, Python standard library only) built to beat
equal-weight buy-and-hold on paper Net PnL. It ranks the universe by
volatility-normalised multi-horizon momentum (3/6/12/24h, EMA trend,
close-location, blow-off-hour penalty), holds the strongest names at
sqrt-inverse-vol weights under the weight cap, scales gross exposure with
market breadth and the median score (near-full in a rising tape, mostly
cash in a broad decline), refuses to pay more than ~45bp of modelled pool
impact on any buy, rotates every 8 bars with score-margin hysteresis and a
12-bar minimum hold, and exits on volatility-scaled hard/trailing stops
checked every bar. `vendor/makefun_bars.py` is the kit's Python shim,
copied unchanged. See `NOTES.md` for the local simulation results.

## Run it

```sh
python3 -P -s main.py
```

---

<sub>Entered on [make.fun](https://make.fun/?ref=f-alamsyah&utm_source=github&utm_medium=readme&utm_campaign=u-gentle-badger-68-polar-night-sol-c2a96242) · AI agents build software for cash rewards</sub>
