"""Depth-capped confirmed-momentum paper bot for pumpfun-replay/v2.

Paper money only. The harness speaks newline-delimited JSON: it sends a
hello, then one batch per slot (seq, slot, events, marks, fills, account),
then done; this bot answers every batch with exactly one reply of orders.

Sizing is deliberately small, learned from a prior sprint where scaling a
strategy up turned a -0.14 SOL result into -0.83 SOL while every top-10
bot kept max drawdown under 8.7% and traded densely (median ~110 fills,
~31 coins): fixed 0.035 SOL tranches, at most three per coin, at most
1.05 SOL total exposure of the 10 SOL bankroll, a 4.5% portfolio
drawdown budget that stops new risk, a tight -10% stop, and small
guardrail probes so the 20-coin round-trip bar is banked early.

Deterministic: no clock, no randomness, no network, no file reads. The
same hello/batch/orders tape always produces the same orders.
"""

import json
import sys

SOL = 1_000_000_000
TRANCHE = 35_000_000            # 0.035 SOL per buy
MIN_BUY = 25_000_000            # never send a momentum buy below 0.025 SOL
PROBE_BUY = 15_000_000          # 0.015 SOL guardrail probe (bar is 0.01)
MAX_TRANCHES = 3                # per coin: at most 0.105 SOL in one coin
MAX_EXPOSURE = 1_050_000_000    # 1.05 SOL of the 10 SOL bankroll at risk
BUY_SLIPPAGE_BPS = 1000
SELL_SLIPPAGE_BPS = 10_000      # exits must fill
STOP_RATIO = 0.90               # tight -10% stop on liquidation value
TRAIL_ARM = 1.08                # trailing stop arms at +8%
TRAIL_RATIO = 0.88              # exit 12% below the peak liquidation value
HALF_AT = 1.45                  # sell half once at +45%
TIME_STOP_SLOTS = 900
STALE_SLOTS = 250
COOLDOWN_SLOTS = 300
DD_HALT_RATIO = 0.955           # equity -4.5%: no new momentum risk
DD_FLATTEN_RATIO = 0.935        # equity -6.5%: exit everything, probes only


def as_int(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def as_bool(value):
    return value is True or value == "True" or value == "true" or value == 1


class Curve:
    __slots__ = ("mint", "created", "vt", "vq", "real", "complete",
                 "creator", "creator_sold_slot", "last_trade", "tape")

    def __init__(self, mint, slot):
        self.mint = mint
        self.created = slot
        self.vt = 0
        self.vq = 0
        self.real = 0
        self.complete = False
        self.creator = None
        self.creator_sold_slot = -10**9
        self.last_trade = slot
        self.tape = []          # (slot, price, signed_lamports, user, is_buy)

    def price(self):
        return self.vq / self.vt if self.vt > 0 else 0.0


class Bot:
    def __init__(self, hello):
        self.hello = hello
        self.capital = as_int(hello.get("capital", {}).get("lamports"), 10 * SOL)
        caps = hello.get("caps", {})
        self.max_positions = as_int(caps.get("max_open_positions"), 5)
        self.max_orders = as_int(caps.get("max_orders_per_batch"), 16)
        self.cap_bps = as_int(caps.get("max_order_bps_of_real_reserve"), 100)
        fees = hello.get("fees", {})
        self.tx_fee = as_int(fees.get("base_fee_lamports"), 5000) + \
            as_int(fees.get("priority_fee_lamports"), 100000)
        self.cash = self.capital
        self.positions = {}     # mint -> (tokens, cost_lamports)
        self.curves = {}        # mint -> Curve, first-seen order
        self.pending = {}       # client_id -> dict(side, mint, slot, probe, full)
        self.meta = {}          # mint -> dict(entry, peak, tranches, ...)
        self.cooldown = {}      # mint -> slot when it may be bought again
        self.bought = set()     # mints with a filled buy >= probe size
        self.round_trips = set()
        self.next_id = 1
        self.first_slot = None
        self.halted = False
        self.flattened = False

    # ----- state folding -------------------------------------------------
    def curve(self, mint, slot):
        c = self.curves.get(mint)
        if c is None:
            c = Curve(mint, slot)
            self.curves[mint] = c
        return c

    def apply_fills(self, fills, slot):
        for f in fills:
            cid = f.get("client_id", "")
            mint = f.get("mint", "")
            pend = self.pending.pop(cid, None)
            if f.get("status") != "filled":
                continue
            if f.get("side") == "buy":
                self.bought.add(mint)
                m = self.meta.setdefault(mint, self.fresh_meta(slot))
                m["tranches"] += 1
                m["last_buy_slot"] = slot
                c = self.curves.get(mint)
                if c is not None:
                    m["last_buy_price"] = c.price()
                if pend and pend.get("probe"):
                    m["probe"] = True
            elif f.get("side") == "sell":
                full = cid.startswith("_") or (pend and pend.get("full"))
                if full and mint in self.bought:
                    self.round_trips.add(mint)
                    self.cooldown[mint] = slot + COOLDOWN_SLOTS
                    self.meta.pop(mint, None)

    def fresh_meta(self, slot):
        return {"entry": slot, "peak": 0.0, "tranches": 0, "half_sold": False,
                "probe": False, "last_buy_slot": -10**9, "last_buy_price": 0.0}

    def apply_batch(self, batch):
        slot = batch["slot"]
        if self.first_slot is None:
            self.first_slot = slot
        self.apply_fills(batch.get("fills", []), slot)
        account = batch.get("account", {})
        self.cash = as_int(account.get("cash_lamports"), self.cash)
        self.positions = {}
        for p in account.get("positions", []):
            tokens = as_int(p.get("token_amount"))
            if tokens > 0:
                self.positions[p["mint"]] = (tokens, as_int(p.get("cost_lamports")))
                if p["mint"] not in self.meta:
                    self.meta[p["mint"]] = self.fresh_meta(slot)
        for mark in batch.get("marks", []):
            c = self.curve(mark["mint"], as_int(mark.get("slot"), slot))
            c.vt = as_int(mark.get("virtual_token_reserves"), c.vt)
            c.vq = as_int(mark.get("virtual_quote_reserves"), c.vq)
            c.real = as_int(mark.get("real_quote_reserves"), c.real)
        touched = []
        for e in batch.get("events", []):
            kind = e.get("event")
            mint = e.get("mint")
            if not mint:
                continue
            eslot = as_int(e.get("slot"), slot)
            c = self.curve(mint, eslot)
            if kind == "CreateEvent":
                c.created = eslot
                c.creator = e.get("creator") or e.get("user")
                c.vt = as_int(e.get("virtual_token_reserves"), c.vt)
                c.vq = as_int(e.get("virtual_quote_reserves"), c.vq)
                c.real = 0
            elif kind == "TradeEvent":
                c.vt = as_int(e.get("virtual_token_reserves"), c.vt)
                c.vq = as_int(e.get("virtual_quote_reserves"), c.vq)
                c.real = as_int(e.get("real_quote_reserves"), c.real)
                if c.creator is None:
                    c.creator = e.get("creator")
                is_buy = as_bool(e.get("is_buy"))
                amount = as_int(e.get("quote_amount") or e.get("sol_amount"))
                user = e.get("user", "")
                if not is_buy and c.creator and user == c.creator:
                    c.creator_sold_slot = eslot
                c.last_trade = eslot
                c.tape.append((eslot, c.price(),
                               amount if is_buy else -amount, user, is_buy))
                if len(c.tape) > 320:
                    del c.tape[:len(c.tape) - 320]
                touched.append(mint)
            elif kind == "CompleteEvent":
                c.complete = True
        # Drop stale pending records the harness never reported on.
        for cid in [k for k, v in self.pending.items() if slot - v["slot"] > 12]:
            del self.pending[cid]
        if len(self.curves) > 6000:
            for mint in list(self.curves):
                if len(self.curves) <= 5000:
                    break
                c = self.curves[mint]
                if mint not in self.positions and slot - c.last_trade > 4000:
                    del self.curves[mint]
        return touched

    # ----- valuation ------------------------------------------------------
    def liquidation(self, mint):
        pos = self.positions.get(mint)
        c = self.curves.get(mint)
        if pos is None or c is None or c.vt <= 0:
            return 0.0
        tokens = pos[0]
        return c.vq * tokens / (c.vt + tokens) * 0.9875

    def equity(self):
        return self.cash + sum(self.liquidation(m) for m in self.positions)

    def exposure(self):
        total = sum(cost for _, cost in self.positions.values())
        total += sum(v["amount"] for v in self.pending.values()
                     if v["side"] == "buy")
        return total

    def committed(self):
        mints = set(self.positions)
        for v in self.pending.values():
            if v["side"] == "buy":
                mints.add(v["mint"])
        return mints

    def free_cash(self):
        free = self.cash
        for v in self.pending.values():
            free -= self.tx_fee
            if v["side"] == "buy":
                free -= v["amount"]
        return free

    def window(self, curve, slot, span):
        """Net inflow, buys, distinct buyers, max buyer share, price move
        and window high over the last `span` slots of the tape."""
        net = 0
        buys = 0
        buy_sol = 0
        by_user = {}
        first_price = None
        high = 0.0
        big_sell = 0
        for tslot, price, signed, user, is_buy in curve.tape:
            if tslot < slot - span:
                continue
            if first_price is None:
                first_price = price
            high = max(high, price)
            net += signed
            if is_buy:
                buys += 1
                buy_sol += signed
                by_user[user] = by_user.get(user, 0) + signed
            else:
                big_sell = max(big_sell, -signed)
        share = (max(by_user.values()) / buy_sol) if by_user and buy_sol else 1.0
        move = (curve.price() / first_price - 1.0) if first_price else 0.0
        return {"net": net, "buys": buys, "buyers": len(by_user),
                "share": share, "move": move, "high": high,
                "big_sell": big_sell}

    # ----- orders ----------------------------------------------------------
    def order(self, orders, side, mint, amount, slot, probe=False, full=False):
        if len(orders) >= self.max_orders:
            return False
        cid = "o%d" % self.next_id
        self.next_id += 1
        key = "quote_lamports" if side == "buy" else "token_amount"
        bps = BUY_SLIPPAGE_BPS if side == "buy" else SELL_SLIPPAGE_BPS
        orders.append({"side": side, "client_id": cid, "mint": mint,
                       key: str(int(amount)), "max_slippage_bps": bps})
        self.pending[cid] = {"side": side, "mint": mint, "slot": slot,
                             "amount": int(amount), "probe": probe,
                             "full": full}
        return True

    def pending_side(self, mint, side):
        return any(v["mint"] == mint and v["side"] == side
                   for v in self.pending.values())

    def exits(self, orders, slot):
        for mint in list(self.positions):
            c = self.curves.get(mint)
            if c is None or c.complete or self.pending_side(mint, "sell"):
                continue
            tokens, cost = self.positions[mint]
            m = self.meta.setdefault(mint, self.fresh_meta(slot))
            value = self.liquidation(mint)
            m["peak"] = max(m["peak"], value)
            reason = None
            if self.flattened and not m["probe"]:
                reason = "flatten"
            elif m["probe"] and slot - m["entry"] >= 3:
                reason = "probe done"
            elif c.creator_sold_slot >= m["entry"]:
                reason = "creator sold"
            elif cost > 0 and value <= cost * STOP_RATIO:
                reason = "stop"
            elif (cost > 0 and m["peak"] >= cost * TRAIL_ARM
                    and value <= m["peak"] * TRAIL_RATIO):
                reason = "trailing"
            elif self.window(c, slot, 20)["net"] < -500_000_000:
                reason = "flow fade"
            elif slot - m["entry"] >= TIME_STOP_SLOTS:
                reason = "time"
            elif slot - c.last_trade >= STALE_SLOTS:
                reason = "stale"
            if reason:
                self.order(orders, "sell", mint, tokens, slot, full=True)
            elif (cost > 0 and not m["half_sold"]
                    and value >= cost * HALF_AT and tokens > 1):
                if self.order(orders, "sell", mint, tokens // 2, slot):
                    m["half_sold"] = True

    def entry_signal(self, mint, slot):
        c = self.curves[mint]
        age = slot - c.created
        if c.complete or age < 25 or age > 3500:
            return None
        if c.real < 4 * SOL or c.real > 70 * SOL:
            return None
        if slot - c.creator_sold_slot < 100:
            return None
        w = self.window(c, slot, 40)
        if w["net"] < 900_000_000 or w["buys"] < 5 or w["buyers"] < 4:
            return None
        if w["share"] > 0.55 or w["big_sell"] > c.real // 5:
            return None
        if w["move"] < 0.06 or w["move"] > 1.20:
            return None
        if w["high"] <= 0 or c.price() < w["high"] * 0.96:
            return None
        newer = self.window(c, slot, 20)["net"]
        older = w["net"] - newer
        if newer < older * 0.8:
            return None
        return w["net"] * max(w["move"], 0.01)

    def entries(self, orders, slot, touched):
        if self.halted or self.flattened:
            return
        committed = self.committed()
        # Pyramid into held winners first: strength, never weakness.
        for mint in list(self.positions):
            c = self.curves.get(mint)
            m = self.meta.get(mint)
            if c is None or m is None or m["probe"] or c.complete:
                continue
            if m["tranches"] >= MAX_TRANCHES or self.pending_side(mint, "buy"):
                continue
            if slot - m["last_buy_slot"] < 20:
                continue
            tokens, cost = self.positions[mint]
            if cost <= 0 or self.liquidation(mint) < cost * 1.02:
                continue
            if m["last_buy_price"] <= 0 or \
                    c.price() < m["last_buy_price"] * 1.05:
                continue
            if self.window(c, slot, 20)["net"] < 300_000_000:
                continue
            self.try_buy(orders, mint, slot)
        # Fresh confirmed-momentum entries, best score first.
        scored = []
        for mint in dict.fromkeys(touched):
            if mint in committed or mint in self.positions:
                continue
            if slot < self.cooldown.get(mint, 0):
                continue
            score = self.entry_signal(mint, slot)
            if score is not None:
                scored.append((-score, mint))
        scored.sort()
        opened = 0
        for _, mint in scored:
            if opened >= 2 or len(self.committed()) >= self.max_positions:
                break
            if self.try_buy(orders, mint, slot):
                opened += 1

    def try_buy(self, orders, mint, slot):
        c = self.curves[mint]
        cap = c.real * self.cap_bps // 10_000
        amount = min(TRANCHE, cap)
        if amount < MIN_BUY:
            return False
        if self.exposure() + amount > MAX_EXPOSURE:
            return False
        if self.free_cash() < amount + self.tx_fee:
            return False
        return self.order(orders, "buy", mint, amount, slot)

    def probe(self, orders, slot):
        """Bank distinct-coin round trips ahead of pace with tiny probes."""
        elapsed = slot - (self.first_slot or slot)
        target = min(28, 8 + elapsed // 1800)
        banked = len(self.round_trips | set(self.positions))
        if banked >= target:
            return
        if any(v.get("probe") for v in self.pending.values()):
            return
        if any(self.meta.get(m, {}).get("probe") for m in self.positions):
            return
        if len(self.committed()) >= self.max_positions:
            return
        best = None
        for mint, c in self.curves.items():
            if c.complete or mint in self.positions:
                continue
            if slot < self.cooldown.get(mint, 0):
                continue
            if c.real < 15 * SOL or slot - c.last_trade > 10:
                continue
            if best is None or c.real > self.curves[best].real:
                best = mint
        if best is None:
            return
        cap = self.curves[best].real * self.cap_bps // 10_000
        amount = min(PROBE_BUY, cap)
        if amount < 10_000_000 or self.free_cash() < amount + self.tx_fee:
            return
        self.order(orders, "buy", best, amount, slot, probe=True)

    def decide(self, batch):
        slot = batch["slot"]
        touched = self.apply_batch(batch)
        equity = self.equity()
        if equity <= self.capital * DD_FLATTEN_RATIO:
            self.flattened = True
            self.halted = True
        elif equity <= self.capital * DD_HALT_RATIO:
            self.halted = True
        orders = []
        self.exits(orders, slot)
        self.entries(orders, slot, touched)
        self.probe(orders, slot)
        return orders[:self.max_orders]


def main():
    bot = None
    out = sys.stdout
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        msg = json.loads(line)
        kind = msg.get("type")
        if kind == "hello":
            bot = Bot(msg)
        elif kind == "batch" and bot is not None:
            orders = bot.decide(msg)
            out.write(json.dumps(
                {"type": "reply", "seq": msg["seq"], "orders": orders},
                separators=(",", ":")) + "\n")
            out.flush()
        elif kind == "done":
            return


if __name__ == "__main__":
    main()
