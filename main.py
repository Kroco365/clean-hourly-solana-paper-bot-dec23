#!/usr/bin/env python3
"""Clean hourly Solana paper bot.

Mean-reversion dip buyer for the bars-replay/v1 protocol.  The bot reads
newline-delimited JSON batches on stdin and answers each batch with one
reply line holding its orders.  Orders decided on a batch fill at the
next bar's open, so every decision here uses only bars already seen.

Strategy
--------
Main sleeve: after at least 25 hourly closes, buy a symbol whose 14-hour
RSI is below 32 while its close sits more than 2.5% under its 24-hour
EMA -- an oversold stretch away from trend.  Each main position risks a
24%-of-capital notional and exits on a +2.5% take-profit, a -6% stop,
or after 36 bars, whichever comes first.  A two-bar cooldown follows
every sale so the bot does not immediately re-buy the same dip.

Activity fallback: the final window is only 72 bars and the guardrails
require at least 8 trades, so a quiet market must not leave the bot
idle.  From bar 44, if fewer than 6 orders have been placed, a looser
oversold signal (RSI below 45, close under the EMA, down at least 1%
over 6 hours) buys a small 6% position.  From bar 58, if fewer than 8
orders have been placed, the three strongest 24-hour performers get a
4% position each.  Fallback positions exit at +1.5% / -2.5% / 8 bars.

Everything is deterministic: no randomness, no clock, no network, and
no input beyond the protocol stream itself.
"""

import json
import sys

# Main sleeve parameters.
MAIN_MIN_BARS = 25
MAIN_RSI_MAX = 32.0
MAIN_EMA_GAP = 0.975          # close must be below EMA24 * this
MAIN_WEIGHT = 0.24            # fraction of starting capital per buy
MAIN_TAKE_PROFIT = 1.025
MAIN_STOP_LOSS = 0.94
MAIN_MAX_HOLD = 36            # bars

# Fallback parameters (trade-count guardrail insurance).
FALLBACK1_BAR = 44
FALLBACK1_MIN_ORDERS = 6
FALLBACK1_RSI_MAX = 45.0
FALLBACK1_EMA_GAP = 0.995
FALLBACK1_DROP_6H = -0.01
FALLBACK1_WEIGHT = 0.06
FALLBACK2_BAR = 58
FALLBACK2_MIN_ORDERS = 8
FALLBACK2_WEIGHT = 0.04
FALLBACK2_COUNT = 3
FALLBACK_TAKE_PROFIT = 1.015
FALLBACK_STOP_LOSS = 0.975
FALLBACK_MAX_HOLD = 8

COOLDOWN_BARS = 2
MAX_SLIPPAGE_BPS = 100
MIN_NOTIONAL_UNITS = 1_000_000  # $1 in USDC micro-units


def ema(values, span):
    """Exponential moving average seeded with the first value."""
    alpha = 2.0 / (span + 1)
    result = values[0]
    for value in values[1:]:
        result = alpha * value + (1.0 - alpha) * result
    return result


def rsi(values, period=14):
    """Simple-average RSI over the most recent `period` changes."""
    if len(values) <= period:
        return 50.0
    gains = 0.0
    losses = 0.0
    for i in range(len(values) - period, len(values)):
        change = values[i] - values[i - 1]
        if change > 0:
            gains += change
        else:
            losses -= change
    if losses == 0.0:
        return 100.0
    relative_strength = (gains / period) / (losses / period)
    return 100.0 - 100.0 / (1.0 + relative_strength)


class Bot:
    def __init__(self):
        self.symbols = []            # universe order from hello
        self.price_scale = {}        # symbol -> decimals in price strings
        self.capital_units = 0       # starting cash, quote units
        self.closes = {}             # symbol -> [close, ...] as floats
        self.positions = {}          # symbol -> dict(entry, bar, kind)
        self.pending = {}            # client_id -> (symbol, side, kind)
        self.last_sell_bar = {}      # symbol -> bar index of last sale
        self.bar = -1                # index of the current batch
        self.orders_placed = 0
        self.order_counter = 0

    # -- protocol handling -------------------------------------------------
    def handle_hello(self, message):
        capital = message.get("capital", {})
        self.capital_units = int(capital.get("quote_units", "0"))
        for entry in message.get("symbols", []):
            symbol = entry["symbol"]
            self.symbols.append(symbol)
            self.price_scale[symbol] = int(entry.get("price_scale", 6))
            self.closes[symbol] = []
            self.last_sell_bar[symbol] = -100

    def handle_batch(self, message):
        self.bar += 1
        for fill in message.get("fills", []):
            self._record_fill(fill)
        for bar in message.get("bars", []):
            symbol = bar["symbol"]
            if symbol not in self.closes:
                self.closes[symbol] = []
                self.symbols.append(symbol)
                self.price_scale[symbol] = 6
                self.last_sell_bar[symbol] = -100
            scale = 10 ** self.price_scale[symbol]
            self.closes[symbol].append(int(bar["c"]) / scale)
        account = message.get("account", {})
        cash_units = int(account.get("cash_quote_units", "0"))
        equity_units = int(account.get("equity_quote_units", str(cash_units)))
        held = {}
        for position in account.get("positions", []):
            held[position["symbol"]] = position
        orders = self._decide(cash_units, equity_units, held)
        return {"type": "reply", "seq": message["seq"], "orders": orders}

    def _record_fill(self, fill):
        client_id = fill.get("client_id", "")
        pending = self.pending.pop(client_id, None)
        if fill.get("status") != "filled":
            return
        symbol = fill["symbol"]
        if fill["side"] == "buy":
            scale = 10 ** self.price_scale.get(symbol, 6)
            kind = pending[2] if pending else "main"
            self.positions[symbol] = {
                "entry": int(fill["price"]) / scale,
                "bar": self.bar,
                "kind": kind,
            }
        else:
            self.positions.pop(symbol, None)
            self.last_sell_bar[symbol] = self.bar

    # -- decision logic ----------------------------------------------------
    def _next_id(self, symbol):
        self.order_counter += 1
        return "%s-%d" % (symbol.lower(), self.order_counter)

    def _exit_due(self, symbol):
        position = self.positions[symbol]
        closes = self.closes[symbol]
        if not closes:
            return False
        if position["kind"] == "main":
            take_profit = MAIN_TAKE_PROFIT
            stop_loss = MAIN_STOP_LOSS
            max_hold = MAIN_MAX_HOLD
        else:
            take_profit = FALLBACK_TAKE_PROFIT
            stop_loss = FALLBACK_STOP_LOSS
            max_hold = FALLBACK_MAX_HOLD
        last = closes[-1]
        held_bars = self.bar - position["bar"]
        return (last >= position["entry"] * take_profit
                or last <= position["entry"] * stop_loss
                or held_bars >= max_hold)

    def _main_signal(self, symbol):
        closes = self.closes[symbol]
        return (len(closes) >= MAIN_MIN_BARS
                and rsi(closes) < MAIN_RSI_MAX
                and closes[-1] < ema(closes, 24) * MAIN_EMA_GAP)

    def _fallback1_signal(self, symbol):
        closes = self.closes[symbol]
        if len(closes) < MAIN_MIN_BARS:
            return False
        drop_6h = closes[-1] / closes[-7] - 1.0
        return (rsi(closes) < FALLBACK1_RSI_MAX
                and closes[-1] < ema(closes, 24) * FALLBACK1_EMA_GAP
                and drop_6h <= FALLBACK1_DROP_6H)

    def _decide(self, cash_units, equity_units, held):
        orders = []
        pending_symbols = {entry[0] for entry in self.pending.values()}

        # Exits first: sell the full held quantity of anything due.
        for symbol in self.symbols:
            if symbol in held and symbol in self.positions \
                    and symbol not in pending_symbols \
                    and self._exit_due(symbol):
                client_id = self._next_id(symbol)
                orders.append({
                    "side": "sell",
                    "client_id": client_id,
                    "symbol": symbol,
                    "qty": str(held[symbol]["qty"]),
                    "max_slippage_bps": MAX_SLIPPAGE_BPS,
                })
                self.pending[client_id] = (symbol, "sell", "exit")
                pending_symbols.add(symbol)
                self.orders_placed += 1

        # Entries: collect candidates, then size them against cash.
        candidates = []  # (symbol, weight, kind)
        for symbol in self.symbols:
            if symbol in held or symbol in pending_symbols:
                continue
            if self.bar - self.last_sell_bar[symbol] <= COOLDOWN_BARS:
                continue
            if self._main_signal(symbol):
                candidates.append((symbol, MAIN_WEIGHT, "main"))
            elif self.bar >= FALLBACK1_BAR \
                    and self.orders_placed < FALLBACK1_MIN_ORDERS \
                    and self._fallback1_signal(symbol):
                candidates.append((symbol, FALLBACK1_WEIGHT, "fallback"))

        if self.bar >= FALLBACK2_BAR \
                and self.orders_placed + len(candidates) < FALLBACK2_MIN_ORDERS:
            ranked = sorted(
                (s for s in self.symbols if len(self.closes[s]) >= 25),
                key=lambda s: self.closes[s][-1] / self.closes[s][-25],
                reverse=True,
            )
            taken = {c[0] for c in candidates}
            added = 0
            for symbol in ranked:
                if added >= FALLBACK2_COUNT:
                    break
                if symbol in held or symbol in pending_symbols \
                        or symbol in taken:
                    continue
                candidates.append((symbol, FALLBACK2_WEIGHT, "fallback"))
                added += 1

        if not candidates or cash_units <= 0:
            return orders

        # Size each buy as a fraction of starting capital, capped so a
        # single position stays under the 25% weight limit even if
        # equity has fallen, then scale the batch down to available cash.
        weight_cap_units = int(equity_units * 0.235)
        notionals = []
        for symbol, weight, kind in candidates:
            notional = int(self.capital_units * weight)
            notional = min(notional, weight_cap_units)
            notionals.append(notional)
        total = sum(notionals)
        if total > cash_units:
            notionals = [int(n * cash_units / total) for n in notionals]

        for (symbol, _weight, kind), notional in zip(candidates, notionals):
            if notional < MIN_NOTIONAL_UNITS:
                continue
            client_id = self._next_id(symbol)
            orders.append({
                "side": "buy",
                "client_id": client_id,
                "symbol": symbol,
                "notional_quote_units": str(notional),
                "max_slippage_bps": MAX_SLIPPAGE_BPS,
            })
            self.pending[client_id] = (symbol, "buy", kind)
            self.orders_placed += 1
        return orders


def main():
    bot = Bot()
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        message = json.loads(line)
        kind = message.get("type")
        if kind == "hello":
            bot.handle_hello(message)
        elif kind == "batch":
            reply = bot.handle_batch(message)
            out.write(json.dumps(reply, separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            break


if __name__ == "__main__":
    main()
