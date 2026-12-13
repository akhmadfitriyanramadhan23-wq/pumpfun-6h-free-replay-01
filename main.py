#!/usr/bin/env python3
"""Pause-at-the-Gate Rider -- a pump.fun bonding-curve paper-trading bot.

Protocol: agent-fun/replay/v2 (newline-delimited JSON on stdin/stdout).
Standard library only, no network, no clock, no randomness: the same event
stream always produces the same orders, byte for byte.

The one fact this bot is built around
-------------------------------------
Orders fill two slots after they are decided.  On a pump.fun curve that is
moving vertically, two slots is a different price: chasing a coin while its
reserve is printing straight up means systematically buying the top of the
burst that attracted you, and most bursts are other holders' exit liquidity.
So this bot never buys a vertical print.  It buys the pause after strength.

Sleeve A -- pause at the gate (the money sleeve).  A coin that has already
climbed to a 48-76 SOL real reserve, whose reserve is up strongly over the
last ~6 minutes, but whose last ~30 seconds are flat to slightly down: the
climb happened, the coin did not dump during the pause, and completion
(~85 SOL) is close enough that finishing the curve is a large multiple of
the remaining distance.  Breadth is required -- many distinct buyers and a
buy-dominated tape over the window -- so one wallet painting the reserve
does not qualify.  These get the largest size the 1%-of-reserve cap allows.

Sleeve B -- clean launch (small).  A young coin at 14-45 SOL reserve whose
tape so far is essentially all buys from many distinct wallets.  Most
launches die; the ones with no seller at all and broad participation are
the least-bad early bet, so they are taken small.

Guardrail filler (tiny).  The harness wants round trips on at least 20
coins.  If the run ages without enough qualifying coins, progressively
weaker momentum setups are taken at mungil size -- just over the 0.01 SOL
round-trip minimum -- so completing the guardrail never risks the account.

Exits are marked honestly: every position is valued at what a sale into its
curve would actually realise (constant-product price impact, the ~1.25%
protocol+creator fee, the transaction fee), never at screen price.  Against
that mark: a tight 6% hard stop, a dump detector (reserve falling fast means
holders are leaving; leave with them), staged profit-taking into strength,
a trailing stop that banks most of a good move, and time stops that recycle
the five position slots.  A coin within sight of completion is held for the
harness close at completion, the best exit on the curve.  A portfolio loss
brake halves size after -0.8 SOL and stops fresh risk after -1.6 SOL,
except for the tiny filler trades the guardrail still needs.
"""

import bisect
import json
import math
import sys

SOL = 1_000_000_000

# --------------------------------------------------------------------------
# Tunables.  Reserves/flows in SOL, windows in slots (~0.4 s each).
# --------------------------------------------------------------------------

FLOW_FAST_WINDOW = 75         # ~30 s
FLOW_MID_WINDOW = 300         # ~2 min
FLOW_SLOW_WINDOW = 900        # ~6 min
TAPE_WINDOW = 900             # buyer-breadth / buy-share lookback

# Sleeve A: pause near completion.
A_MIN_RESERVE_SOL = 48.0
A_MAX_RESERVE_SOL = 76.0
A_MIN_FLOW_SLOW_SOL = 4.0
A_FLOW_FAST_MIN_SOL = -2.0    # flat to slightly down: the pause
A_FLOW_FAST_MAX_SOL = 1.5     # ...but never a vertical print
A_MIN_UNIQUE_BUYERS = 8
A_MIN_BUY_SHARE = 0.60
A_MAX_PULLBACK_FRAC = 0.22
A_STAKE_SOL = 0.45

# Sleeve B: clean launch, all-buy tape, broad participation.
B_MIN_RESERVE_SOL = 14.0
B_MAX_RESERVE_SOL = 45.0
B_MIN_FLOW_MID_SOL = 5.0
B_MIN_UNIQUE_BUYERS = 12
B_MIN_BUY_SHARE = 0.97
B_MAX_AGE_SLOTS = 3_000
B_STAKE_SOL = 0.035

# Guardrail filler tiers: (min reserve, min mid flow, min slow flow,
# min mid trades, stake SOL, max reserve, max age).
FILLER1 = (10.0, 1.5, 3.0, 6, 0.045, 78.0, 20_000)
FILLER2 = (5.0, 0.8, 1.5, 4, 0.030, 80.0, 40_000)
GUARDRAIL_COINS = 20
MIN_ROUND_TRIP_LAMPORTS = 11_000_000

CAP_FRACTION = 0.92           # stay under the 1%-of-reserve cap after latency
MAX_CASH_FRACTION = 0.30

# Exits, as ratios of realised sale proceeds to position cost.
HARD_STOP_RATIO = 0.94
TRAIL_ARM_RATIO = 1.15
TRAIL_GIVEBACK = 0.74
TRAIL_FLOOR_RATIO = 1.02
TAKE_PROFIT_1_RATIO = 1.25
TAKE_PROFIT_2_RATIO = 1.55
DUMP_FLOW_FAST_SOL = -3.5
DUMP_FLOW_MID_SOL = -8.0
DECAY_SLOTS = 600
DECAY_RESERVE_DROP_SOL = 4.0
TIME_STOP_1_SLOTS = 2_500
TIME_STOP_1_RATIO = 1.03
TIME_STOP_2_SLOTS = 5_000
TIME_STOP_2_RATIO = 1.20
MAX_HOLD_SLOTS = 9_000
COMPLETION_HOLD_SOL = 82.0

BRAKE_HALF_SOL = -0.8
BRAKE_STOP_SOL = -1.6

BUY_SLIPPAGE_BPS = 700
SELL_SLIPPAGE_BPS = 2_000
DUMP_SLIPPAGE_BPS = 3_000
FEE_FRACTION = 0.0125


def _int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


class Coin:
    """Everything remembered about one mint's bonding curve and tape."""

    __slots__ = (
        "mint", "created_slot", "first_slot", "last_slot", "complete",
        "virtual_quote", "virtual_token", "real_quote", "peak_real_quote",
        "trades", "history", "tape",
    )

    def __init__(self, mint, slot):
        self.mint = mint
        self.created_slot = None
        self.first_slot = slot
        self.last_slot = slot
        self.complete = False
        self.virtual_quote = 0
        self.virtual_token = 0
        self.real_quote = 0
        self.peak_real_quote = 0
        self.trades = 0
        self.history = []   # [(slot, real_quote_lamports)], recent only
        self.tape = []      # [(slot, is_buy_or_None, sol_lamports, user)]

    @property
    def reserve_sol(self):
        return self.real_quote / SOL

    def note_reserves(self, slot, virtual_quote, virtual_token, real_quote):
        self.last_slot = slot
        if virtual_quote > 0:
            self.virtual_quote = virtual_quote
        if virtual_token > 0:
            self.virtual_token = virtual_token
        if real_quote >= 0:
            self.real_quote = real_quote
            if real_quote > self.peak_real_quote:
                self.peak_real_quote = real_quote

    def note_trade(self, slot, is_buy, sol_lamports, user):
        self.trades += 1
        self.tape.append((slot, is_buy, sol_lamports, user))
        if not self.history or self.history[-1] != (slot, self.real_quote):
            self.history.append((slot, self.real_quote))
        cutoff = slot - (FLOW_SLOW_WINDOW + 600)
        for series in (self.history, self.tape):
            drop = 0
            while drop < len(series) and series[drop][0] < cutoff:
                drop += 1
            if drop > 64:
                del series[:drop]

    def flow_sol(self, slot, window):
        """Reserve change over the last `window` slots, in SOL."""
        hist = self.history
        if not hist:
            return 0.0
        idx = bisect.bisect_right(hist, (slot - window, 1 << 62)) - 1
        base = hist[idx][1] if idx >= 0 else hist[0][1]
        return (self.real_quote - base) / SOL

    def tape_stats(self, slot, window):
        """(trades, unique buyers, buy share of SOL volume) over a window.

        Buy share is None when the tape carries no side information; unique
        buyers is then 0 and callers fall back to raw trade count.
        """
        cutoff = slot - window
        trades = 0
        buyers = set()
        buy_sol = 0
        total_sol = 0
        sided = False
        for s, is_buy, sol, user in reversed(self.tape):
            if s < cutoff:
                break
            trades += 1
            if is_buy is not None:
                sided = True
                total_sol += sol
                if is_buy:
                    buy_sol += sol
                    if user:
                        buyers.add(user)
        share = (buy_sol / total_sol) if sided and total_sol > 0 else None
        return trades, len(buyers), share

    def age_slots(self, slot):
        start = self.created_slot if self.created_slot is not None else self.first_slot
        return max(0, slot - start)


class Held:
    __slots__ = ("entry_slot", "entry_reserve_sol", "peak_ratio", "stage", "sleeve")

    def __init__(self, slot, reserve_sol, sleeve):
        self.entry_slot = slot
        self.entry_reserve_sol = reserve_sol
        self.peak_ratio = 1.0
        self.stage = 0
        self.sleeve = sleeve


class Rider:
    def __init__(self, hello):
        caps = hello.get("caps") or {}
        fees = hello.get("fees") or {}
        self.max_positions = _int(caps.get("max_open_positions"), 5) or 5
        self.max_orders = _int(caps.get("max_orders_per_batch"), 16) or 16
        self.cap_bps = _int(caps.get("max_order_bps_of_real_reserve"), 100)
        self.tx_fee = _int(fees.get("base_fee_lamports"), 5_000) + _int(
            fees.get("priority_fee_lamports"), 100_000
        )
        self.capital = _int((hello.get("capital") or {}).get("lamports"), 10 * SOL)
        self.cash = self.capital
        self.positions = {}
        self.coins = {}
        self.held = {}
        self.pending = {}
        self.bought = set()
        self.cooldown_until = {}
        self.first_slot = None
        self.order_seq = 0

    # -- state folding -----------------------------------------------------

    def coin(self, mint, slot):
        c = self.coins.get(mint)
        if c is None:
            c = Coin(mint, slot)
            self.coins[mint] = c
        return c

    @staticmethod
    def _reserves(event):
        vq = _int(event.get("virtual_quote_reserves") or event.get("virtual_sol_reserves"))
        vt = _int(event.get("virtual_token_reserves"))
        rq = _int(event.get("real_quote_reserves") or event.get("real_sol_reserves"))
        return vq, vt, rq

    def fold(self, batch):
        slot = _int(batch.get("slot"))
        if self.first_slot is None:
            self.first_slot = slot
        for fill in batch.get("fills") or []:
            if not isinstance(fill, dict):
                continue
            order = self.pending.pop(fill.get("client_id"), None)
            if order is not None and fill.get("status") == "rejected":
                mint = order["mint"]
                self.cooldown_until[mint] = slot + 600
                if order["side"] == "buy" and mint not in self.positions:
                    self.bought.discard(mint)
                    self.held.pop(mint, None)
        account = batch.get("account") or {}
        self.cash = _int(account.get("cash_lamports"), self.cash)
        positions = {}
        for p in account.get("positions") or []:
            if isinstance(p, dict) and _int(p.get("token_amount")) > 0:
                positions[p.get("mint")] = (
                    _int(p.get("token_amount")),
                    _int(p.get("cost_lamports")),
                )
        self.positions = positions
        for mint in list(self.held):
            if mint not in positions and not self._pending_for(mint):
                del self.held[mint]
        for mark in batch.get("marks") or []:
            if isinstance(mark, dict) and mark.get("mint"):
                c = self.coin(mark["mint"], _int(mark.get("slot"), slot))
                c.note_reserves(_int(mark.get("slot"), slot), *self._reserves(mark))
        traded = []
        for event in batch.get("events") or []:
            if not isinstance(event, dict) or not event.get("mint"):
                continue
            mint = event["mint"]
            eslot = _int(event.get("slot"), slot)
            kind = event.get("event")
            c = self.coin(mint, eslot)
            if kind == "CreateEvent":
                c.created_slot = eslot
                c.note_reserves(eslot, *self._reserves(event))
                if not c.history:
                    c.history.append((eslot, c.real_quote))
            elif kind == "TradeEvent":
                c.note_reserves(eslot, *self._reserves(event))
                is_buy = event.get("is_buy")
                if not isinstance(is_buy, bool):
                    is_buy = None
                sol = _int(event.get("sol_amount") or event.get("quote_amount"))
                c.note_trade(eslot, is_buy, sol, event.get("user"))
                traded.append(mint)
            elif kind == "CompleteEvent":
                c.complete = True
                c.last_slot = eslot
        return slot, traded

    def _pending_for(self, mint):
        return any(o["mint"] == mint for o in self.pending.values())

    def free_cash(self):
        free = self.cash
        for o in self.pending.values():
            free -= self.tx_fee
            if o["side"] == "buy":
                free -= o["quote_lamports"]
        return free

    # -- valuation ---------------------------------------------------------

    def realised_value(self, coin, token_amount):
        """Lamports a sale of `token_amount` into this curve would net."""
        if token_amount <= 0 or coin.virtual_quote <= 0 or coin.virtual_token <= 0:
            return 0
        k = coin.virtual_quote * coin.virtual_token
        gross = coin.virtual_quote - k // (coin.virtual_token + token_amount)
        if gross <= 0:
            return 0
        if coin.real_quote > 0:
            gross = min(gross, coin.real_quote)
        return max(0, int(gross * (1.0 - FEE_FRACTION)) - self.tx_fee)

    def equity_estimate(self):
        total = self.cash
        for mint, (tokens, _cost) in self.positions.items():
            c = self.coins.get(mint)
            if c is not None:
                total += self.realised_value(c, tokens)
        return total

    # -- exits -------------------------------------------------------------

    def exit_orders(self, slot):
        orders = []
        for mint in sorted(self.positions):
            if self._pending_for(mint):
                continue
            tokens, cost = self.positions[mint]
            c = self.coins.get(mint)
            if c is None or c.complete or tokens <= 0:
                continue
            held = self.held.get(mint)
            if held is None:
                held = Held(slot, c.reserve_sol, "A")
                self.held[mint] = held
            value = self.realised_value(c, tokens)
            ratio = value / cost if cost > 0 else 1.0
            if ratio > held.peak_ratio:
                held.peak_ratio = ratio
            held_slots = slot - held.entry_slot
            flow_fast = c.flow_sol(slot, FLOW_FAST_WINDOW)
            flow_mid = c.flow_sol(slot, FLOW_MID_WINDOW)

            sell_all = None
            sell_part = 0
            if c.reserve_sol >= COMPLETION_HOLD_SOL and flow_fast > DUMP_FLOW_FAST_SOL:
                continue
            if flow_fast <= DUMP_FLOW_FAST_SOL or flow_mid <= DUMP_FLOW_MID_SOL:
                sell_all = DUMP_SLIPPAGE_BPS
            elif cost > 0 and ratio <= HARD_STOP_RATIO:
                sell_all = SELL_SLIPPAGE_BPS
            elif (
                held.peak_ratio >= TRAIL_ARM_RATIO
                and ratio <= max(TRAIL_FLOOR_RATIO, held.peak_ratio * TRAIL_GIVEBACK)
                and ratio < held.peak_ratio
            ):
                sell_all = SELL_SLIPPAGE_BPS
            elif held.stage == 0 and ratio >= TAKE_PROFIT_1_RATIO:
                sell_part = tokens // 2
                held.stage = 1
            elif held.stage == 1 and ratio >= TAKE_PROFIT_2_RATIO:
                sell_part = tokens // 2
                held.stage = 2
            elif (
                held_slots >= DECAY_SLOTS
                and c.reserve_sol <= held.entry_reserve_sol - DECAY_RESERVE_DROP_SOL
                and ratio < 0.97
            ):
                sell_all = SELL_SLIPPAGE_BPS
            elif held_slots >= TIME_STOP_1_SLOTS and ratio < TIME_STOP_1_RATIO:
                sell_all = SELL_SLIPPAGE_BPS
            elif held_slots >= TIME_STOP_2_SLOTS and ratio < TIME_STOP_2_RATIO:
                sell_all = SELL_SLIPPAGE_BPS
            elif held_slots >= MAX_HOLD_SLOTS and not (
                c.reserve_sol >= 76.0 and flow_mid > 0
            ):
                sell_all = SELL_SLIPPAGE_BPS

            if sell_all is not None:
                orders.append(self._order("sell", mint, tokens, sell_all))
            elif sell_part > 0:
                orders.append(self._order("sell", mint, sell_part, SELL_SLIPPAGE_BPS))
        return orders

    # -- entries -----------------------------------------------------------

    def filler_tier(self, slot):
        if len(self.bought) >= GUARDRAIL_COINS:
            return 0
        elapsed = slot - (self.first_slot or slot)
        if elapsed >= 30_000 or (elapsed >= 15_000 and len(self.bought) < 10):
            return 2
        if elapsed >= 15_000 or (elapsed >= 8_000 and len(self.bought) < 5):
            return 1
        return 0

    def classify(self, slot, c):
        """Return (sleeve, score, stake_sol) if this coin qualifies, else None."""
        reserve = c.reserve_sol
        flow_fast = c.flow_sol(slot, FLOW_FAST_WINDOW)
        flow_mid = c.flow_sol(slot, FLOW_MID_WINDOW)
        flow_slow = c.flow_sol(slot, FLOW_SLOW_WINDOW)
        trades_tape, uniq_buyers, buy_share = c.tape_stats(slot, TAPE_WINDOW)
        trades_mid, _, _ = c.tape_stats(slot, FLOW_MID_WINDOW)
        peak_sol = c.peak_real_quote / SOL

        # Sleeve A: strength, then a pause, near the completion gate.
        if (
            A_MIN_RESERVE_SOL <= reserve <= A_MAX_RESERVE_SOL
            and flow_slow >= A_MIN_FLOW_SLOW_SOL
            and A_FLOW_FAST_MIN_SOL <= flow_fast <= A_FLOW_FAST_MAX_SOL
            and peak_sol - reserve <= A_MAX_PULLBACK_FRAC * peak_sol
            and (buy_share is None or buy_share >= A_MIN_BUY_SHARE)
            and (uniq_buyers >= A_MIN_UNIQUE_BUYERS or trades_tape >= 20)
        ):
            score = (
                3.0
                + 0.08 * reserve
                + 0.7 * math.log1p(max(flow_slow, 0.0))
                + 0.5 * math.log1p(uniq_buyers)
                - 0.4 * abs(flow_fast)
            )
            return "A", score, A_STAKE_SOL

        # Sleeve B: clean launch, essentially no seller yet.
        if (
            B_MIN_RESERVE_SOL <= reserve <= B_MAX_RESERVE_SOL
            and flow_mid >= B_MIN_FLOW_MID_SOL
            and c.age_slots(slot) <= B_MAX_AGE_SLOTS
            and buy_share is not None
            and buy_share >= B_MIN_BUY_SHARE
            and uniq_buyers >= B_MIN_UNIQUE_BUYERS
        ):
            score = 1.5 + 0.4 * math.log1p(flow_mid) + 0.3 * math.log1p(uniq_buyers)
            return "B", score, B_STAKE_SOL

        # Guardrail filler: only when pacing demands it, always tiny.
        tier = self.filler_tier(slot)
        if tier:
            min_r, min_mid, min_slow, min_trades, stake, max_r, max_age = (
                FILLER1 if tier == 1 else FILLER2
            )
            if (
                min_r <= reserve <= max_r
                and flow_mid >= min_mid
                and flow_slow >= min_slow
                and flow_fast >= -1.0
                and trades_mid >= min_trades
                and c.age_slots(slot) <= max_age
            ):
                return "F", 0.5 + 0.2 * math.log1p(max(flow_mid, 0.0)), stake
        return None

    def entry_orders(self, slot, traded, budget):
        orders = []
        if budget <= 0:
            return orders
        pnl_sol = (self.equity_estimate() - self.capital) / SOL
        brake = 1.0
        if pnl_sol <= BRAKE_HALF_SOL:
            brake = 0.5
        stop_fresh = pnl_sol <= BRAKE_STOP_SOL and len(self.bought) >= GUARDRAIL_COINS

        scored = []
        seen = set()
        for mint in traded:
            if mint in seen:
                continue
            seen.add(mint)
            if mint in self.positions or mint in self.bought:
                continue
            if self._pending_for(mint) or slot < self.cooldown_until.get(mint, 0):
                continue
            c = self.coins.get(mint)
            if c is None or c.complete:
                continue
            verdict = self.classify(slot, c)
            if verdict is None:
                continue
            sleeve, score, stake = verdict
            if stop_fresh and sleeve != "F":
                continue
            scored.append((-score, mint, sleeve, stake))
        scored.sort()

        committed = len(
            set(self.positions)
            | {o["mint"] for o in self.pending.values() if o["side"] == "buy"}
        )
        free = self.free_cash()
        for _neg, mint, sleeve, stake_sol in scored:
            if len(orders) >= budget or committed >= self.max_positions:
                break
            c = self.coins[mint]
            cap = c.real_quote * self.cap_bps // 10_000
            amount = min(
                int(cap * CAP_FRACTION),
                int(stake_sol * brake * SOL),
                int(free * MAX_CASH_FRACTION),
            )
            if amount < MIN_ROUND_TRIP_LAMPORTS or free < amount + self.tx_fee:
                continue
            orders.append(self._order("buy", mint, amount, BUY_SLIPPAGE_BPS))
            self.bought.add(mint)
            self.held[mint] = Held(slot, c.reserve_sol, sleeve)
            free -= amount + self.tx_fee
            committed += 1
        return orders

    # -- plumbing ----------------------------------------------------------

    def _order(self, side, mint, amount, slippage_bps):
        self.order_seq += 1
        order = {
            "side": side,
            "client_id": "r%d" % self.order_seq,
            "mint": mint,
            "max_slippage_bps": int(slippage_bps),
        }
        if side == "buy":
            order["quote_lamports"] = str(int(amount))
        else:
            order["token_amount"] = str(int(amount))
        self.pending[order["client_id"]] = {
            "side": side,
            "mint": mint,
            "quote_lamports": int(amount) if side == "buy" else 0,
        }
        return order

    def on_batch(self, batch):
        slot, traded = self.fold(batch)
        orders = self.exit_orders(slot)
        orders.extend(self.entry_orders(slot, traded, self.max_orders - len(orders)))
        return orders[: self.max_orders]


def main():
    rider = None
    out = sys.stdout
    for raw in sys.stdin.buffer:
        line = raw.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            continue
        if not isinstance(msg, dict):
            continue
        kind = msg.get("type")
        if kind == "hello":
            rider = Rider(msg)
        elif kind == "batch":
            if rider is None:
                rider = Rider({})
            try:
                orders = rider.on_batch(msg)
            except Exception as exc:  # never crash the run on one bad batch
                print("batch error: %r" % (exc,), file=sys.stderr)
                orders = []
            reply = {"type": "reply", "seq": msg.get("seq", 0), "orders": orders}
            out.write(json.dumps(reply, separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            break


if __name__ == "__main__":
    main()
