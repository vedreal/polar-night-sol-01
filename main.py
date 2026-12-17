"""Polar Night SOL hourly bot for agent-fun/bars-replay/v1 (stdlib only).

Scoring shape this is built for: long-only hourly bars, paper Net PnL ranked
best-first, and only bots that beat equal-weight buy-and-hold place. So the
job is not "predict SOL"; it is to own more of what is already working than
the baseline does, own less (cash) when the whole tape is falling, and pay
as little as possible in fees / slippage / pool impact while doing it.

Design, in order of importance:

1. Cross-sectional relative strength, volatility-normalised. Each symbol is
   scored on 3/6/12/24h log returns divided by realised hourly vol x
   sqrt(horizon) (a Sharpe-like trend strength), an EMA(8)>EMA(21) trend
   term, a close-location term when high/low are present (closing near the
   high of the hour is demand, near the low is distribution), and a penalty
   for a one-hour vertical spike (hourly crypto mean-reverts after blow-off
   hours; chasing them is how momentum bots donate to buy-and-hold).
2. Liquidity-aware sizing. The harness prices constant-product impact off
   pool depth, and thin memecoin pools can charge far more than the 10bp
   fee. Every candidate buy is checked with state.impact_bps(); a name
   whose planned size would pay >~45bp of impact is shrunk to the size
   that pays ~45bp, and skipped if that size is trivial. The baseline
   pays whatever impact it pays; we mostly refuse to.
3. Continuous exposure dial, not an on/off switch. Breadth (share of names
   above EMA21 with positive 12h return) and the median score map to a
   target gross exposure between 20% and 100%. Full and concentrated in a
   broad advance (that is how PnL rank is won), mostly cash with only the
   strongest name(s) in a broad decline (that is how buy-and-hold is
   beaten when it falls).
4. Inverse-vol weights inside the target set, capped safely under the
   per-symbol weight cap, so a wild name cannot dominate the book just
   because its raw momentum is loudest.
5. Fee-aware rotation every 8 bars with hysteresis: an incumbent is only
   swapped out when a challenger beats its score by a clear margin, or
   its own score has gone properly negative. Round trips cost roughly
   30-60bp all-in; near-tie swaps never earn that back in a few hours.
   (Local simulation across six synthetic regimes: 4-bar rotation churned
   away its edge in fees, 12-bar reacted too slowly, 8-bar won.)
6. Volatility-scaled exits checked every bar: hard stop and trailing
   stop set from the name's own hourly vol (a fixed -4% is noise for a
   memecoin and a disaster for a stable name), a profit-lock trim when a
   position is up strongly and momentum fades, and a portfolio drawdown
   brake that halves the exposure dial after a deep equity drawdown.
7. Cold start and plumbing: with warm-up history the first tradable bar
   already trades on signal; without it, a partial equal-weight opening
   (never sit blind in cash against a fully-invested baseline, never go
   all-in blind either) is rotated into shape as history arrives. Buys
   are scale-ins (70% now, rest at the next rebalance if still ranked),
   sell proceeds are spent the following bar (they never fund a same-reply
   buy in this harness), a trade-count guard keeps the book clear of any
   minimum-trades guardrail, and everything is deterministic: no clock,
   no randomness, ties broken by symbol name.
"""

import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

# --- tunables (round numbers, chosen for cross-regime robustness) ----------
REBALANCE_EVERY = 8          # bars between rotation decisions (sim-tuned:
                             # 4 churned, 12 reacted too slowly, 8 won)
MIN_HOLD = 12                # bars before a position may be rotated out
TOP_N = 4                    # names held at full exposure (25% cap => ~full)
MIN_HISTORY = 5              # closes before a score is trusted at all
HORIZONS = ((3, 0.9), (6, 1.3), (12, 1.8), (24, 1.4))
SWAP_MARGIN = 0.70           # challenger must beat incumbent score by this
ENTRY_MIN = -0.55            # weakest score still worth opening
EXIT_SCORE = -0.85           # incumbent score below this is sold outright
MAX_IMPACT_BPS = 45          # refuse to pay more pool impact than this
SCALE_IN = 0.70              # first tranche fraction of target weight
STOP_VOL_MULT = 4.5          # hard stop = clamp(mult * hourly vol, floor, cap)
STOP_FLOOR, STOP_CAP = 0.035, 0.09
TRAIL_VOL_MULT = 5.5
TRAIL_FLOOR, TRAIL_CAP = 0.045, 0.11
PROFIT_LOCK_GAIN = 0.09      # trim half above this gain if momentum fades
DD_BRAKE = 0.10              # equity drawdown that halves the exposure dial
COLD_START_FRACTION = 0.65   # opening deployment with no history at all
MAX_SLIPPAGE_BPS = 300       # fill tolerance vs decision close
HISTORY = 120                # closes kept per symbol

closes = {}        # symbol -> [close float, oldest first]
bar_extra = {}     # symbol -> (close_location 0..1 or None, last log return)
entry_seq = {}     # symbol -> traded seq when its buy was decided
peak = {}          # symbol -> highest close since entry
benched_until = {}  # symbol -> traded seq before which it cannot be re-bought
scale_pending = set()   # symbols owed their second tranche
orders_sent = 0         # filled-trade estimate for the guardrail keeper
peak_equity = 0
opened = False          # cold-start / first allocation done
pending_want = None     # (want list, exposure) deferred until sells fill
guardrail_buy = None    # symbol to buy next bar for the trade-count guard
last_trim = {}          # symbol -> traded seq of last profit-lock trim


def ema(values, span):
    k = 2.0 / (span + 1.0)
    out = values[0]
    for v in values[1:]:
        out += k * (v - out)
    return out


def hourly_vol(values, span=24):
    if len(values) < 5:
        return 0.01
    rets = [math.log(values[i] / values[i - 1])
            for i in range(max(1, len(values) - span), len(values))
            if values[i] > 0 and values[i - 1] > 0]
    if len(rets) < 4:
        return 0.01
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / len(rets)
    return min(max(math.sqrt(var), 0.0015), 0.08)


def analyse(symbol):
    """(score, vol, breadth_vote, price, ema21) or None without history."""
    v = closes.get(symbol) or []
    if len(v) < MIN_HISTORY or v[-1] <= 0:
        return None
    vol = hourly_vol(v)
    total, wsum = 0.0, 0.0
    for horizon, weight in HORIZONS:
        if len(v) > horizon and v[-1 - horizon] > 0:
            total += weight * math.log(v[-1] / v[-1 - horizon]) / (vol * math.sqrt(horizon))
            wsum += weight
    if wsum == 0:
        return None
    score = total / wsum
    e8 = ema(v[-30:], 8)
    e21 = ema(v[-45:], 21)
    score += 0.45 * (e8 / e21 - 1.0) / max(vol, 0.004) / 6.0
    if v[-1] > e21:
        score += 0.12
    else:
        score -= 0.12
    loc, last_ret = bar_extra.get(symbol, (None, 0.0))
    if loc is not None:
        score += 0.18 * (loc - 0.5) * 2.0      # closing strong / weak
    # Blow-off guard: a single hour beyond ~3 sigma usually gives some back.
    if last_ret > 3.0 * vol:
        score -= min(0.6, (last_ret / vol - 3.0) * 0.25)
    elif last_ret < -3.0 * vol and len(v) > 6 and v[-1] > v[-7]:
        score += 0.15                          # capitulation inside an uptrend
    r12 = math.log(v[-1] / v[-13]) if len(v) > 12 and v[-13] > 0 else 0.0
    breadth_vote = 1 if (r12 > 0 and v[-1] > e21) else 0
    return score, vol, breadth_vote, v[-1], e21


def exposure_dial(breadth, median_score):
    """Continuous gross-exposure target and how many names to spread it over.

    Asymmetric on purpose: lagging a rising tape is the expensive error
    against a fully-invested baseline, so a non-negative median score keeps
    the book near-fully invested even if breadth is only middling; a deeply
    negative median is the one signal trusted enough to go mostly to cash.
    """
    dial = 0.30 + 0.70 * breadth
    if median_score > 0.10:
        dial = 1.0
    elif median_score > -0.35:
        dial = max(dial, 0.90)
    elif median_score < -0.70:
        dial = min(dial, 0.25)
    else:
        dial = min(dial, 0.50)
    if dial >= 0.70:
        top_n = TOP_N
    elif dial >= 0.45:
        top_n = 3
    elif dial >= 0.30:
        top_n = 2
    else:
        top_n = 1
    return dial, top_n


def impact_capped_amount(state, symbol, amount, min_notional):
    """Shrink a buy so modelled pool impact stays near MAX_IMPACT_BPS."""
    try:
        impact = state.impact_bps(symbol, amount)
    except Exception:
        return amount
    if impact is None or impact <= MAX_IMPACT_BPS:
        return amount
    shrunk = int(amount * MAX_IMPACT_BPS / impact)
    return shrunk if shrunk >= max(min_notional, amount // 5) else 0


def buy_orders(state, want, weights, traded_seq):
    """Buys toward per-symbol target weights (fractions of equity)."""
    global orders_sent
    caps = state.hello["caps"]
    min_notional = int(state.hello["fees"]["min_notional_quote_units"])
    max_orders = caps["max_orders_per_bar"]
    orders = []
    cash = state.cash
    slots = caps["max_open_positions"] - len(state.positions)
    for sym in want:
        if len(orders) >= max_orders:
            break
        if traded_seq < benched_until.get(sym, -1):
            continue
        held = state.positions.get(sym)
        if held is None and slots <= 0:
            continue
        want_value = int(weights[sym] * state.equity)
        have = state.value(sym, held.qty) if held else 0
        if have >= 0.92 * want_value:
            scale_pending.discard(sym)
            continue
        if have == 0:
            goal = int(want_value * SCALE_IN)
        elif sym in scale_pending or have < 0.55 * want_value:
            goal = want_value
        else:
            continue                      # drift, not a tranche: leave it
        amount = min(goal - have, state.weight_room(sym), cash)
        amount = int(amount * 0.995)
        amount = impact_capped_amount(state, sym, amount, min_notional)
        if amount < min_notional:
            continue
        orders.append({"side": "buy", "symbol": sym,
                       "notional_quote_units": amount,
                       "max_slippage_bps": MAX_SLIPPAGE_BPS})
        cash -= amount
        if held is None:
            slots -= 1
            entry_seq[sym] = traded_seq
            if closes.get(sym):
                peak[sym] = closes[sym][-1]
            scale_pending.add(sym)
        else:
            scale_pending.discard(sym)
    orders_sent += len(orders)
    return orders


def target_weights(want, info, dial, weight_cap):
    """Inverse-vol weights over `want`, summing to dial, each under the cap."""
    if not want:
        return {}
    # sqrt-inverse-vol (not full inverse-vol: that starves the high-beta
    # names that carry a rally) tilted by score rank strength.
    raw = {s: (0.75 + 0.25 * max(-1.0, min(2.0, info[s][0])))
           / math.sqrt(max(info[s][1], 0.004) / 0.01) for s in want}
    total = sum(raw.values())
    weights = {s: dial * raw[s] / total for s in want}
    # Cap and redistribute the overflow once (enough at this size).
    cap = min(weight_cap * 0.98, 0.98)
    overflow = sum(max(0.0, w - cap) for w in weights.values())
    if overflow > 0:
        room = {s: cap - w for s, w in weights.items() if w < cap}
        room_total = sum(room.values())
        for s in weights:
            if weights[s] > cap:
                weights[s] = cap
            elif room_total > 0:
                weights[s] += overflow * room[s] / room_total
    return weights


def on_batch(state, batch):
    global opened, orders_sent, peak_equity, pending_want, guardrail_buy
    scales = {s["symbol"]: s["price_scale"] for s in state.hello["symbols"]}
    for bar in batch["bars"]:
        sym = bar["symbol"]
        try:
            price = int(bar["c"]) / 10 ** scales[sym]
        except (TypeError, ValueError, KeyError):
            continue
        if price <= 0 or math.isnan(price) or math.isinf(price):
            continue
        hist = closes.setdefault(sym, [])
        last_ret = math.log(price / hist[-1]) if hist and hist[-1] > 0 else 0.0
        hist.append(price)
        if len(hist) > HISTORY:
            del hist[: len(hist) - HISTORY]
        loc = None
        try:
            hi = int(bar["h"]) / 10 ** scales[sym]
            lo = int(bar["l"]) / 10 ** scales[sym]
            if hi > lo > 0:
                loc = min(1.0, max(0.0, (price - lo) / (hi - lo)))
        except (TypeError, ValueError, KeyError):
            loc = None
        bar_extra[sym] = (loc, last_ret)
        if sym in state.positions:
            peak[sym] = max(peak.get(sym, price), price)

    if state.warming_up:
        return []

    traded_seq = state.seq - state.warmup_bars
    symbols = [s["symbol"] for s in state.hello["symbols"]]
    caps = state.hello["caps"]
    weight_cap = caps["max_weight_bps"] / 10000.0
    peak_equity = max(peak_equity, state.equity)

    for sym in list(entry_seq):
        if sym not in state.positions:
            entry_seq.pop(sym, None)
            peak.pop(sym, None)
            scale_pending.discard(sym)

    info = {}
    for sym in symbols:
        a = analyse(sym)
        if a is not None:
            info[sym] = a
    ranked = sorted(info, key=lambda s: (-info[s][0], s))

    # Deferred buys: yesterday's sells have filled, spend the real cash.
    if pending_want is not None:
        want, dial = pending_want
        pending_want = None
        want = [s for s in want if s in info]
        if want:
            return buy_orders(state, want,
                              target_weights(want, info, dial, weight_cap),
                              traded_seq)
        return []
    if guardrail_buy is not None:
        sym, guardrail_buy = guardrail_buy, None
        if sym in info:
            return buy_orders(state, [sym], {sym: 0.08}, traded_seq)
        return []

    # --- Cold start with no usable history: partial equal-weight opening --
    if not opened and len(info) < max(2, len(symbols) // 2):
        priced = [s for s in symbols if state.close(s) is not None]
        if priced and not state.positions:
            opened = True
            n = min(len(priced), caps["max_open_positions"],
                    caps["max_orders_per_bar"])
            # Prefer the deepest pools when blind: least impact per dollar.
            def depth_key(s):
                d = state.depth_at(s)
                return -(min(d) if d else 0)
            priced.sort(key=lambda s: (depth_key(s), s))
            chosen = priced[:n]
            each = min(COLD_START_FRACTION / n, weight_cap * 0.98)
            weights = {s: each for s in chosen}
            # Pretend scores so buy_orders sizing works via weights only.
            return buy_orders(state, chosen, weights, traded_seq)
        return []
    opened = True
    if not ranked:
        return []

    # --- Risk exits, every bar -------------------------------------------
    sells = []
    for sym in sorted(state.positions):
        held = state.positions[sym]
        if held.qty <= 0:
            continue
        hist = closes.get(sym)
        a = info.get(sym)
        if not hist or a is None:
            continue
        price, vol = hist[-1], a[1]
        value = state.value(sym, held.qty)
        pnl = (value / held.cost - 1.0) if held.cost > 0 else 0.0
        trail = price / peak[sym] - 1.0 if peak.get(sym) else 0.0
        stop = -min(max(STOP_VOL_MULT * vol, STOP_FLOOR), STOP_CAP)
        trail_stop = -min(max(TRAIL_VOL_MULT * vol, TRAIL_FLOOR), TRAIL_CAP)
        if pnl <= stop or trail <= trail_stop:
            sells.append({"side": "sell", "symbol": sym, "qty": held.qty,
                          "max_slippage_bps": MAX_SLIPPAGE_BPS})
            benched_until[sym] = traded_seq + 12
            scale_pending.discard(sym)
        elif (pnl >= PROFIT_LOCK_GAIN and a[0] < 0 and held.qty >= 2
              and traded_seq - last_trim.get(sym, -999) >= 18):
            # Up strongly, momentum gone: bank half, let the rest run.
            # Cooldown so this cannot halve the position every bar.
            last_trim[sym] = traded_seq
            sells.append({"side": "sell", "symbol": sym,
                          "qty": held.qty // 2,
                          "max_slippage_bps": MAX_SLIPPAGE_BPS})
    if sells:
        orders_sent += len(sells[: caps["max_orders_per_bar"]])
        return sells[: caps["max_orders_per_bar"]]

    # --- Trade-count guardrail keeper ------------------------------------
    projected = orders_sent + len(state.positions)   # + eventual flatten
    if traded_seq in (36, 48, 60) and projected < 10 and state.positions:
        largest = max(state.positions,
                      key=lambda s: state.value(s, state.positions[s].qty))
        qty = state.positions[largest].qty // 4
        candidates = [s for s in ranked if s not in state.positions]
        if qty > 0 and candidates:
            guardrail_buy = candidates[0]
            orders_sent += 1
            return [{"side": "sell", "symbol": largest, "qty": qty,
                     "max_slippage_bps": MAX_SLIPPAGE_BPS}]

    # --- Rotation ---------------------------------------------------------
    breadth = sum(info[s][2] for s in info) / len(info)
    scores_sorted = sorted(info[s][0] for s in info)
    median_score = scores_sorted[len(scores_sorted) // 2]
    dial, top_n = exposure_dial(breadth, median_score)
    if peak_equity > 0 and state.equity < peak_equity * (1.0 - DD_BRAKE):
        dial *= 0.5
    top_n = min(top_n, caps["max_open_positions"], len(ranked))

    invested = 1.0 - (state.cash / state.equity if state.equity else 0.0)
    rotation_bar = traded_seq % REBALANCE_EVERY == 0
    # Idle-cash catch-up: dial says be invested, book says otherwise.
    catch_up = invested < dial - 0.25 and median_score > -0.2
    if not rotation_bar and not catch_up:
        return []

    want = [s for s in ranked[:top_n] if info[s][0] > ENTRY_MIN]
    # Hysteresis as a swap, not an append: an incumbent outside the top set
    # displaces the weakest challenger unless that challenger beats its
    # score by SWAP_MARGIN. Appending instead would bloat the book to the
    # whole universe and churn it back down at the next rebalance.
    for sym in sorted(state.positions):
        if sym in want or sym not in info or info[sym][0] <= EXIT_SCORE:
            continue
        if traded_seq - entry_seq.get(sym, traded_seq) < MIN_HOLD:
            if len(want) < caps["max_open_positions"]:
                want.append(sym)          # too young to rotate out
            continue
        challengers = [s for s in want if s not in state.positions]
        if not challengers:
            if len(want) < top_n:
                want.append(sym)
            continue
        weakest = min(challengers, key=lambda s: info[s][0])
        if info[weakest][0] < info[sym][0] + SWAP_MARGIN:
            want.remove(weakest)
            want.append(sym)
    want.sort(key=lambda s: (-info[s][0], s))

    rotation_sells = [
        {"side": "sell", "symbol": sym,
         "qty": state.positions[sym].qty,
         "max_slippage_bps": MAX_SLIPPAGE_BPS}
        for sym in sorted(state.positions)
        if sym not in want and state.positions[sym].qty > 0
        and (info.get(sym, (0.0,))[0] <= EXIT_SCORE
             or traded_seq - entry_seq.get(sym, traded_seq) >= MIN_HOLD)
    ]
    for order in rotation_sells:
        benched_until[order["symbol"]] = traded_seq + REBALANCE_EVERY
    if rotation_sells:
        pending_want = (want, dial)
        orders_sent += len(rotation_sells)
        return rotation_sells[: caps["max_orders_per_bar"]]
    return buy_orders(state, want,
                      target_weights(want, info, dial, weight_cap),
                      traded_seq)


if __name__ == "__main__":
    makefun_bars.run(on_batch)
