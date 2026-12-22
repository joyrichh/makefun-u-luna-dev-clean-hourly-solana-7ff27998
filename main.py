"""Volatility-targeted trend bot for agent-fun/bars-replay/v1 (hourly Solana bars).

Edge, in one paragraph: buy-and-hold owns all seven assets at equal weight
through every tape. This bot only owns assets that are (a) above their long
EMA and (b) showing positive risk-adjusted momentum (trailing return divided
by trailing volatility), sizes the survivors inverse-volatility capped at
25% each, scales total gross exposure by the realised-volatility regime and
by a drawdown governor, and rebalances every 6 bars behind a fee-aware
hysteresis band with partial adjustment so it does not churn on noise. In a
down tape it sits mostly in cash and beats buy-and-hold by avoidance; in an
up tape it concentrates in the strongest risk-adjusted names. Small probe
trades guarantee the minimum trade count even if nothing ever qualifies.

All parameters are round, a-priori values (6-bar rebalance, 24-bar momentum,
48-bar EMA, top 4, 25% cap, 0.8%/h vol target); nothing is fitted to the
dev window. Deterministic: no clock, no network, no randomness.
"""

import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

REBALANCE_EVERY = 6        # bars between rebalances
MOMENTUM_BARS = 24         # trailing return / vol lookback
EMA_SPAN = 48              # long regime EMA
MIN_HISTORY = 7            # closes needed before first decision
TOP_N = 4                  # most names held at once
MAX_WEIGHT = 0.25          # per-symbol cap (matches harness cap)
VOL_TARGET = 0.008         # 0.8% hourly realised-vol target for gross scaling
VOL_FLOOR = 0.002          # 0.2%/h floor so calm assets are not over-sized
GROSS_MIN = 0.30
HYSTERESIS = 0.025         # ignore target drifts under 2.5% of equity
PARTIAL = 0.80             # move 80% of the way to target each rebalance
STOP_LOSS = 0.05           # exit a position down 5% from cost (fees included)
PROBE_WEIGHT = 0.01        # 1% probe while nothing qualifies
MAX_SLIPPAGE_BPS = 500
DEFENSIVE = ("SOL", "WETH", "JITOSOL")  # probe candidates, calmest first choice by score

history = {}      # symbol -> [close, ...] one per batch (latest close carried forward)
ema = {}          # symbol -> EMA value (seeded at first close)
peak_equity = 0
probe_symbol = None
probe_sell_at = -1
pending_retry = False  # buys were cash-capped behind sells; retry next bar


def log_returns(closes, n):
    seg = closes[-(n + 1):]
    return [math.log(seg[i] / seg[i - 1]) for i in range(1, len(seg)) if seg[i - 1] > 0 and seg[i] > 0]


def realised_vol(closes):
    rets = log_returns(closes, MOMENTUM_BARS)
    if len(rets) < 3:
        return None
    mean = sum(rets) / len(rets)
    var = sum((r - mean) ** 2 for r in rets) / len(rets)
    return max(math.sqrt(var), VOL_FLOOR)


def signals(state):
    """Per-symbol (score, vol) for symbols passing the regime filter, best first."""
    ranked = []
    for sym in sorted(history):
        closes = history[sym]
        if len(closes) < MIN_HISTORY or state.close(sym) is None:
            continue
        look = min(MOMENTUM_BARS, len(closes) - 1)
        if look < 6:
            continue
        ret = closes[-1] / closes[-1 - look] - 1.0
        vol = realised_vol(closes)
        if vol is None:
            continue
        # Risk-adjusted momentum: return per unit of hourly vol over the window.
        score = ret / (vol * math.sqrt(look))
        ret6 = closes[-1] / closes[-7] - 1.0
        ranked.append((sym, score, vol, ret, ret6))
    # Regime filter: above the long EMA, a real (half-sigma) risk-adjusted
    # uptrend over the lookback, and still rising over the last 6 bars so a
    # fading bounce is not bought.
    eligible = [
        r for r in ranked
        if r[1] >= 0.5 and r[4] > 0 and history[r[0]][-1] > ema.get(r[0], 0)
    ]
    eligible.sort(key=lambda r: (-r[1], r[0]))
    ranked.sort(key=lambda r: (-r[1], r[0]))
    return eligible[:TOP_N], ranked


def target_weights(state, eligible):
    if not eligible:
        return {}
    vols = sorted(v for _, _, v, _, _ in eligible)
    median_vol = vols[len(vols) // 2]
    gross = min(1.0, max(GROSS_MIN, VOL_TARGET / median_vol))
    # Drawdown governor: de-risk as equity falls away from its peak.
    if peak_equity > 0:
        dd = 1.0 - state.equity / peak_equity
        if dd > 0.10:
            gross *= 0.25
        elif dd > 0.06:
            gross *= 0.50
        elif dd > 0.03:
            gross *= 0.75
    # Inverse-vol weights, capped at MAX_WEIGHT with redistribution.
    raw = {sym: 1.0 / vol for sym, _, vol, _, _ in eligible}
    weights = {}
    remaining = gross
    pool = dict(raw)
    while pool and remaining > 1e-9:
        total = sum(pool.values())
        capped = [s for s in pool if remaining * pool[s] / total > MAX_WEIGHT]
        if not capped:
            for s in pool:
                weights[s] = remaining * pool[s] / total
            break
        for s in capped:
            weights[s] = MAX_WEIGHT
            remaining -= MAX_WEIGHT
            del pool[s]
    return weights


def on_batch(state, batch):
    global peak_equity, probe_symbol, probe_sell_at, pending_retry
    seq = batch["seq"]
    for sym in state.symbols:
        close = state.close(sym)
        closes = history.setdefault(sym, [])
        if close is not None:
            closes.append(float(close))
            alpha = 2.0 / (EMA_SPAN + 1)
            ema[sym] = float(close) if sym not in ema else ema[sym] + alpha * (float(close) - ema[sym])
        elif closes:
            closes.append(closes[-1])
    peak_equity = max(peak_equity, state.equity)
    if state.warming_up:
        return []

    orders = []
    # Hard stop, checked hourly: a position 5% under water leaves entirely.
    stopped = set()
    for sym, pos in sorted(state.positions.items()):
        if sym == probe_symbol:
            continue
        value = state.value(sym, pos.qty)
        if pos.cost > 0 and value < pos.cost * (1.0 - STOP_LOSS):
            orders.append({"side": "sell", "symbol": sym, "qty": pos.qty,
                           "max_slippage_bps": MAX_SLIPPAGE_BPS})
            stopped.add(sym)
    if stopped:
        pending_retry = True
        return orders

    anchor = state.warmup_bars
    due = seq >= anchor and (seq - anchor) % REBALANCE_EVERY == 0 and seq > anchor or pending_retry
    # First decision needs MIN_HISTORY closes; with a warm-up that is already met.
    if seq == anchor and state.warmup_bars == 0:
        due = False
    if not due:
        return []
    pending_retry = False

    eligible, ranked = signals(state)
    targets = target_weights(state, eligible)
    equity = float(state.equity)
    min_notional = int(state.hello["fees"]["min_notional_quote_units"])

    # Probe exit: sell last probe if it still does not qualify on its own.
    if probe_symbol is not None and probe_symbol in targets:
        probe_symbol = None  # graduated from probe to a real position
    exiting_probe = None
    if probe_symbol is not None and seq >= probe_sell_at and probe_symbol not in targets:
        exiting_probe = probe_symbol
        pos = state.positions.get(probe_symbol)
        if pos is not None:
            orders.append({"side": "sell", "symbol": probe_symbol, "qty": pos.qty,
                           "max_slippage_bps": MAX_SLIPPAGE_BPS})
        probe_symbol = None

    sells, buys = [], []
    for sym in sorted(set(list(state.positions) + list(targets))):
        if sym == exiting_probe:
            continue
        pos = state.positions.get(sym)
        current = state.value(sym, pos.qty) / equity if pos else 0.0
        target = targets.get(sym, 0.0)
        delta = target - current
        if target == 0.0 and pos is not None:
            sells.append({"side": "sell", "symbol": sym, "qty": pos.qty,
                          "max_slippage_bps": MAX_SLIPPAGE_BPS})
        elif delta < -HYSTERESIS and pos is not None:
            frac = min(1.0, -delta * PARTIAL / current) if current > 0 else 1.0
            qty = int(pos.qty * frac)
            if qty > 0 and state.value(sym, qty) >= min_notional:
                sells.append({"side": "sell", "symbol": sym, "qty": qty,
                              "max_slippage_bps": MAX_SLIPPAGE_BPS})
        elif delta > HYSTERESIS or (pos is None and delta > 0.01):
            notional = int(equity * delta * PARTIAL)
            notional = min(notional, state.weight_room(sym))
            if notional >= min_notional:
                score = next((s for name, s, _, _, _ in eligible if name == sym), 0.0)
                buys.append((-score, sym, notional))

    # Probe entry: nothing qualifies and we hold nothing -> 1% in the calmest
    # defensive name with the least-bad risk-adjusted momentum. Sold next
    # rebalance if still unqualified, so a dead tape still prints trades.
    if not targets and not state.positions and probe_symbol is None and not orders:
        cands = [r for r in ranked if r[0] in DEFENSIVE] or ranked
        if cands and len(history.get(cands[0][0], [])) >= MIN_HISTORY:
            sym = cands[0][0]
            notional = min(int(equity * PROBE_WEIGHT), state.weight_room(sym))
            if notional >= min_notional:
                buys.append((0.0, sym, notional))
                probe_symbol = sym
                probe_sell_at = seq + REBALANCE_EVERY

    orders.extend(sells)
    # Buys are funded by cash on hand only (sell proceeds land next bar);
    # if sells blocked the buys, retry on the very next bar.
    cash = int(state.cash * 0.98)
    for _, sym, notional in sorted(buys):
        if notional > cash:
            notional = cash
            if sells or orders:
                pending_retry = True
        if notional >= min_notional:
            orders.append({"side": "buy", "symbol": sym,
                           "notional_quote_units": notional,
                           "max_slippage_bps": MAX_SLIPPAGE_BPS})
            cash -= notional
    return orders[: state.hello["caps"]["max_orders_per_bar"]]


if __name__ == "__main__":
    makefun_bars.run(on_batch)
