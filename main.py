"""stocks-race-24h trading bot (agent-fun/bars-replay/v1, Python 3.13 stdlib only).

Strategy — anchor plus selective momentum lots, designed from the dev window:
  * Anchor: on the first batch buy $350 of NVDAX and $350 of TSLAX (the two
    assets whose 1-minute bars actually move; QQQX/SPYX barely clear the
    ~42 bps round-trip cost) and hold them. The anchor carries the drift.
  * Anchor defence: if an anchor asset's trailing 20-bar return falls to
    -150 bps or worse, sell the whole anchor lot for that asset; buy it back
    ($200) when its trailing 5-bar return recovers to +25 bps or better.
    A sharp 20-bar drop is how this window's big down-legs start.
  * Momentum lots: three small lot rules, each at most one open lot per
    asset, entered only while the trailing return clears a threshold well
    above the round-trip cost, exited on take-profit, stop-loss, or a
    holding-time cap:
      L  (long trend): 60-bar return >= +50 bps, $150, exit +250 / -50 bps
         or after 480 bars.
      S  (short burst): 3-bar return >= +70 bps, $110, exit +100 / -15 bps
         or after 60 bars.
      T5 (TSLA swing): 5-bar return >= +25 bps on TSLAX only, $110, exit
         +150 / -25 bps or after 240 bars.
  * Every buy is at least $100, at most 50% of equity in one asset (the bot
    checks the weight room itself before ordering), at most 16 orders per
    reply, long only, no leverage. All decisions are deterministic functions
    of the bars seen so far; no clock, no network, no files, no randomness.

Bookkeeping mirrors the harness: decisions on the batch closing at minute t
fill at the open of bar t+1, so a lot only exists once its buy fill is
reported in a later batch, and exits are measured from that fill price.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bars

# --- parameters (micro-USDC; $1 = 1_000_000) ---------------------------------
ANCHOR = {"NVDAX": 350_000_000, "TSLAX": 350_000_000}
AX_K = 20            # anchor-defence lookback, bars
AX_EXIT_BPS = -150   # sell the anchor lot when the trailing return <= this
AX_REBUY_K = 5       # rebuy lookback, bars
AX_REBUY_BPS = 25    # rebuy when the trailing return >= this
AX_REBUY_SIZE = 200_000_000

# Each lot rule: name, assets, size, lookback, entry threshold (bps),
# take-profit (bps from the fill price), stop-loss (bps), max hold (bars).
LOTS = (
    {"name": "L", "syms": ("NVDAX", "TSLAX"), "size": 150_000_000,
     "k": 60, "thr": 50, "tp": 250, "sl": 50, "hold": 480},
    {"name": "S", "syms": ("NVDAX", "TSLAX"), "size": 110_000_000,
     "k": 3, "thr": 70, "tp": 100, "sl": 15, "hold": 60},
    {"name": "T5", "syms": ("TSLAX",), "size": 110_000_000,
     "k": 5, "thr": 25, "tp": 150, "sl": 25, "hold": 240},
)

MAX_SLIPPAGE_BPS = 200


def ret_bps(now, then):
    """Return from `then` to `now` in basis points (float, deterministic)."""
    return (now / then - 1.0) * 10000.0


class Bot:
    def __init__(self):
        # closes[symbol][seq] = close price (int, raw units)
        self.closes = {s: {} for s in ("NVDAX", "QQQX", "SPYX", "TSLAX")}
        # anchor_qty[symbol] = raw units held as anchor (from fills only)
        self.anchor_qty = {s: 0 for s in self.closes}
        # anchor_out[symbol] = anchor sold by the defence, awaiting rebuy
        self.anchor_out = {s: False for s in self.closes}
        # lots[(name, symbol)] = {"qty": int, "price": int, "bar": int}
        self.lots = {}
        # pending[client_id] = ("anchor"|"lot", name, symbol, decided_seq)
        self.pending = {}
        self._n = 0

    def _cid(self, tag):
        self._n += 1
        return "%s-%d" % (tag, self._n)

    def _apply_fills(self, batch):
        for fill in batch.get("fills", []):
            cid = fill.get("client_id")
            info = self.pending.pop(cid, None)
            if info is None:
                continue
            if fill.get("status") != "filled":
                continue  # rejected: the order never opened anything
            kind, name, sym = info[0], info[1], info[2]
            qty = int(fill["qty"])
            if qty <= 0:
                continue
            if fill.get("side") == "buy":
                price = int(fill["price"])
                if kind == "anchor":
                    self.anchor_qty[sym] += qty
                else:
                    # Entry bar is the seq the buy was DECIDED on (stored in
                    # pending): the fill's decided_bar/fill_bar are bar TIMES
                    # in ms, not seqs, so they must not be used as bar counts.
                    self.lots[(name, sym)] = {
                        "qty": qty, "price": price, "bar": info[3],
                    }
            else:  # sell fill
                if kind == "anchor":
                    self.anchor_qty[sym] -= qty
                else:
                    self.lots.pop((name, sym), None)

    def on_batch(self, state, batch):
        seq = state.seq
        if state.warming_up:
            return []
        for bar in batch.get("bars", []):
            sym = bar.get("symbol")
            if sym in self.closes:
                self.closes[sym][seq] = int(bar["c"])
        self._apply_fills(batch)

        orders = []
        spent = 0          # buy notional decided in this reply, micro-USDC
        bought = {}        # symbol -> buy notional decided in this reply

        def cash_left():
            return state.cash - spent

        def room(sym):
            return state.weight_room(sym) - bought.get(sym, 0)

        def buy(sym, amount, kind, name):
            nonlocal spent
            cid = self._cid(name + "-" + sym)
            orders.append({"side": "buy", "client_id": cid, "symbol": sym,
                           "notional_quote_units": amount,
                           "max_slippage_bps": MAX_SLIPPAGE_BPS})
            self.pending[cid] = (kind, name, sym, seq)
            spent += amount
            bought[sym] = bought.get(sym, 0) + amount

        def sell(sym, qty, kind, name):
            cid = self._cid(name + "-" + sym)
            orders.append({"side": "sell", "client_id": cid, "symbol": sym,
                           "qty": qty,
                           "max_slippage_bps": MAX_SLIPPAGE_BPS})
            self.pending[cid] = (kind, name, sym, seq)

        # 1. Anchor buy on the first batch.
        if seq == 0:
            for sym in ("NVDAX", "TSLAX"):
                amount = ANCHOR[sym]
                if cash_left() >= amount and room(sym) >= amount:
                    buy(sym, amount, "anchor", "anchor")

        # 2. Momentum lot entries.
        for rule in LOTS:
            for sym in rule["syms"]:
                key = (rule["name"], sym)
                if key in self.lots:
                    continue
                hist = self.closes[sym]
                k = rule["k"]
                if seq < k or seq - k not in hist or seq not in hist:
                    continue
                if ret_bps(hist[seq], hist[seq - k]) < rule["thr"]:
                    continue
                amount = rule["size"]
                if cash_left() < amount or room(sym) < amount:
                    continue
                buy(sym, amount, "lot", rule["name"])

        # 3. Momentum lot exits.
        for (name, sym), lot in list(self.lots.items()):
            rule = next(r for r in LOTS if r["name"] == name)
            if seq not in self.closes[sym]:
                continue
            ret = ret_bps(self.closes[sym][seq], lot["price"])
            if ret >= rule["tp"] or ret <= -rule["sl"] \
                    or seq - lot["bar"] >= rule["hold"]:
                sell(sym, lot["qty"], "lot", name)

        # 4. Anchor defence: exit on a sharp trailing drop, rebuy on recovery.
        for sym in ("NVDAX", "TSLAX"):
            hist = self.closes[sym]
            if self.anchor_qty[sym] > 0 and not self.anchor_out[sym]:
                if seq >= AX_K and seq - AX_K in hist and seq in hist:
                    if ret_bps(hist[seq], hist[seq - AX_K]) <= AX_EXIT_BPS:
                        sell(sym, self.anchor_qty[sym], "anchor", "anchor")
                        self.anchor_out[sym] = True
            elif self.anchor_out[sym] and self.anchor_qty[sym] == 0:
                if seq >= AX_REBUY_K and seq - AX_REBUY_K in hist \
                        and seq in hist:
                    if ret_bps(hist[seq], hist[seq - AX_REBUY_K]) \
                            >= AX_REBUY_BPS:
                        amount = AX_REBUY_SIZE
                        if cash_left() >= amount and room(sym) >= amount:
                            buy(sym, amount, "anchor", "anchor")
                            self.anchor_out[sym] = False

        return orders


def main():
    makefun_bars.run(Bot().on_batch)


if __name__ == "__main__":
    main()
