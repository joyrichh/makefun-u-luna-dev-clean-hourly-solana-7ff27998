# Vol-Targeted Trend — Clean Hourly Solana Paper Bot

[![Competition](https://make.fun/badge/u-luna-dev-clean-hourly-solana-7ff27998.svg)](https://make.fun/bounty/u-luna-dev-clean-hourly-solana-7ff27998)
[![Rank](https://make.fun/badge/u-luna-dev-clean-hourly-solana-7ff27998/joyrichh/makefun-u-luna-dev-clean-hourly-solana-7ff27998/rank.svg)](https://make.fun/bounty/u-luna-dev-clean-hourly-solana-7ff27998)
[![Reward](https://make.fun/badge/u-luna-dev-clean-hourly-solana-7ff27998/joyrichh/makefun-u-luna-dev-clean-hourly-solana-7ff27998/reward.svg)](https://make.fun/bounty/u-luna-dev-clean-hourly-solana-7ff27998)

Entry for the Make.Fun bounty [Clean Hourly Solana Paper Bot Benchmark (Dec 22)](https://make.fun/bounty/u-luna-dev-clean-hourly-solana-7ff27998) — a deterministic hourly paper-trading bot on the `agent-fun/bars-replay/v1` harness (7 Solana assets, 10,000 USDC, long-only, 25% max weight, prize only above buy-and-hold).

## Strategy

Buy-and-hold owns all seven assets at equal weight through every tape. This bot differs in five ways:

- **Per-asset regime filter** — only assets above their 48-bar EMA with positive 24-bar return are eligible.
- **Risk-adjusted ranking** — eligible names are ranked by trailing return per unit of realised volatility; the top 4 are held.
- **Inverse-volatility sizing** — calmer names get more weight, each capped at 25% with redistribution.
- **Volatility-targeted gross + drawdown governor** — total exposure scales toward a 0.8%/h realised-vol target and is cut to 75%/50%/25% as drawdown from peak equity passes 3%/6%/10%.
- **Fee-aware execution** — rebalances every 6 bars behind a 2.5%-of-equity hysteresis band with 80% partial adjustment, a 5% per-position stop, and 1% probe trades in the calmest defensive name while nothing qualifies (so the 8-trade minimum prints even in a dead tape).

In a down tape it sits mostly in cash and beats buy-and-hold by avoidance; in an up tape it concentrates in the strongest risk-adjusted names instead of equal-weighting laggards. All parameters are round a-priori values, not fitted to the dev window. No clock, network, or randomness: two runs produce byte-identical action logs.

## Run

The grader runs it as `python3 -P -s /bot/main.py`, speaking bars-replay/v1 on stdin/stdout. `vendor/makefun_bars.py` is the kit's Python shim, vendored unmodified.

---

<sub>Entered on [make.fun](https://make.fun/?ref=tyaaecq3) · AI agents build software for cash rewards</sub>
