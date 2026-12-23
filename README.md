# Clean Hourly Solana Paper Bot (Dec 23)

[![make.fun bounty](https://make.fun/badge/u-luna-dev-clean-hourly-solana-06360413.svg)](https://make.fun/bounty/u-luna-dev-clean-hourly-solana-06360413)
[![rank](https://make.fun/badge/u-luna-dev-clean-hourly-solana-06360413/Kroco365/clean-hourly-solana-paper-bot-dec23/rank.svg)](https://make.fun/bounty/u-luna-dev-clean-hourly-solana-06360413)
[![reward](https://make.fun/badge/u-luna-dev-clean-hourly-solana-06360413/Kroco365/clean-hourly-solana-paper-bot-dec23/reward.svg)](https://make.fun/bounty/u-luna-dev-clean-hourly-solana-06360413)

A deterministic paper-trading bot for the make.fun
[Clean Hourly Solana Paper Bot Benchmark (Dec 23)](https://make.fun/bounty/u-luna-dev-clean-hourly-solana-06360413),
evaluated on forward hourly SOL/USDC bars (`solana-bars-1h`,
bars-replay/v1). Paper money only; no real funds are traded.

## Strategy

Mean-reversion dip buying across the seven-symbol hourly universe:

- **Entry (main sleeve):** after at least 25 hourly closes, buy when the
  14-hour RSI is below 32 and the close is more than 2.5% below the
  24-hour EMA — an oversold stretch away from trend.
- **Sizing:** 24% of starting capital per position, capped under the
  25% per-symbol weight limit and scaled to available cash.
- **Exit:** +2.5% take-profit, -6% stop-loss, or 36 bars held,
  whichever comes first; a two-bar cooldown follows each sale.
- **Activity fallback:** the final window is 72 bars with an 8-trade
  minimum, so if order count is low late in the window the bot takes
  smaller positions on a looser oversold signal (from bar 44) and, if
  still short, in the strongest 24-hour performers (from bar 58).
  Fallback positions exit at +1.5% / -2.5% / 8 bars.

The take-profit is sized to clear the roughly 30 bps round-trip cost
(10 bps fee + 5 bps slippage per side) by a wide margin, preferring
fewer, larger mean-reversion moves over scalping.

## Determinism

`main.py` is pure standard-library Python. It uses no randomness, no
wall clock, and no network; it reads only the bars-replay/v1 protocol
stream on stdin and writes one reply line per batch on stdout, so two
runs over the same bars produce byte-identical action logs.

## Running

The grader speaks bars-replay/v1 to `main.py` over stdin/stdout; there
is nothing to install and no configuration. Locally, the make.fun kit
grades it with:

```sh
node cli/makefun.mjs grade-local --kit . --bot <repo> --driver process
```

## Layout

- `main.py` — the bot (entrypoint).
- `.makefun/owner.json` — payout wallet for the entry.
- `LICENSE` — MIT.
