"""Closed five-minute signals and minute exits for the V1–V6 comparison."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from engine.constants import COST_PER_SIDE, TICK_SIZE
from engine.costs import net_of_commission
from engine.fangfangtu import FIELDS, replay_day
from engine.stress import adverse_gross

VERSIONS = ("V1", "V2", "V3", "V4", "V5", "V6_stop", "V6")
RISK = 0.005
SCALE = 10000
CENT = round(SCALE * TICK_SIZE)


def outside(p, side):
    return side * ((side * p) // CENT + 1) * CENT


@dataclass(frozen=True)
class Bar:
    o: int
    h: int
    l: int
    c: int

    def oriented(self, side):
        return self if side == 1 else Bar(-self.o, -self.l, -self.h, -self.c)


def aggregate(rows):
    tape = np.rint(
        rows[["open", "high", "low", "close"]].to_numpy(float) * SCALE
    ).astype("int64")
    bars = [
        Bar(int(b[0, 0]), int(b[:, 1].max()), int(b[:, 2].min()), int(b[-1, 3]))
        for b in tape.reshape(-1, 5, 4)
    ]
    return bars, tape.tolist()


def efficiency(window):
    start = window[0].o
    path = sum(
        abs(b.c - a) for a, b in zip([start] + [v.c for v in window[:-1]], window)
    )
    return (window[-1].c - start) / path if path else 0.0


@dataclass(frozen=True)
class Signal:
    side: int
    stop: int = 0


@dataclass
class Pullback:
    """After a trend, require a failed H1 before a second attempt. Mirror for L2."""

    side: int = 0
    peak: int = 0
    bottom: int = 0
    first_low: int | None = None
    failed: bool = False

    def step(self, prev, bar, trend):
        if not self.side:
            if not trend:
                return None
            a, b = prev.oriented(trend), bar.oriented(trend)
            if b.l < a.l and b.h <= a.h:
                self.side, self.peak, self.bottom = trend, a.h, b.l
                self.first_low = None
                self.failed = False
            return None
        side = self.side
        a, b = prev.oriented(side), bar.oriented(side)
        self.bottom = min(self.bottom, b.l)
        if trend == -side:
            self.side = 0
        elif self.failed and b.h > a.h:
            self.side = 0
            if b.c > b.o:
                return Signal(side, outside(side * self.bottom, -side))
        elif b.h >= self.peak:
            self.side = 0
        elif self.first_low is None and b.h > a.h:
            self.first_low = a.l
        elif self.first_low is not None and b.l < self.first_low:
            self.failed = True
        return None


def signals(bars, *, legacy_second=True):
    """Order keys are executable bar indices. Signal at close i trades at open i+1."""
    orders = {k: {} for k in ("V3", "V4", "V5")}
    trend_at = {}
    channel = {}
    pending = None
    pullback = Pullback()
    for i in range(10, len(bars)):
        window = bars[i - 10 : i]
        lo, hi = min(b.l for b in window), max(b.h for b in window)
        channel[i] = (outside(lo, -1), outside(hi, 1))
        er = efficiency(window)
        trend = 1 if er >= 0.4 else -1 if er <= -0.4 else 0
        trend_at[i] = trend
        if i + 1 == len(bars):
            break
        b = bars[i]
        if legacy_second:
            second = pullback.step(bars[i - 1], b, trend)
            if second:
                orders["V4"][i + 1] = second
        if pending:
            side, level, expiry = pending
            v = b.oriented(side)
            if v.c <= level or trend == -side:
                pending = None
            elif v.l <= level and v.c > v.o:
                orders["V3"][i + 1] = Signal(side)
                pending = None
            elif i >= expiry:
                pending = None
        if pending is None and trend and i + 1 not in orders["V3"]:
            level = hi if trend == 1 else -lo
            if trend * b.c > level:
                pending = (trend, level, i + 3)
        if abs(er) <= 0.25 and lo < b.c < hi:
            if b.h > hi and b.l >= lo and b.c < b.o:
                orders["V5"][i + 1] = Signal(-1)
            elif b.l < lo and b.h <= hi and b.c > b.o:
                orders["V5"][i + 1] = Signal(1)
    return orders, trend_at, channel


def size(entry, stop):
    risk = abs(entry - stop) / entry + 2 * COST_PER_SIDE + 2 * TICK_SIZE / entry
    return min(1.0, RISK / risk)


def simulate(version, orders, channel, tape, rows):
    """At most one position. Quantify risk at the signal close before the opening fill."""
    deals = []
    side = 0
    for i in range(10, len(tape) // 5):
        order = orders.get(i)
        if not side and order:
            start = 5 * i
            protection = order.stop if version in ("V6", "V6_stop") else 0
            reference = tape[start - 1][3] / SCALE
            fraction = size(reference, protection / SCALE) if version == "V6" else 1.0
            entry = tape[start][0] / SCALE
            side = order.side
        if not side:
            continue
        stop = channel[i][0 if side == 1 else 1]
        structural = bool(protection and side * (protection - stop) >= 0)
        if structural:
            stop = protection
        for m in range(5 * i, 5 * i + 5):
            op, high, low, _ = tape[m]
            touched = low <= stop if side == 1 else high >= stop
            if touched:
                fill = (min(op, stop) if side == 1 else max(op, stop)) / SCALE
                reason = "structure" if structural else "channel"
            elif m == len(tape) - 1:
                fill = float(rows.close.iat[-1])
                reason = "session_close"
            else:
                continue
            gross = adverse_gross(entry, fill, side, 0.0)
            net = net_of_commission(gross)
            tick = net_of_commission(adverse_gross(entry, fill, side, TICK_SIZE))
            deals.append(
                {
                    "side": "long" if side == 1 else "short",
                    "entry_time": rows.time.iat[start],
                    "entry": entry,
                    "exit_time": rows.time.iat[m],
                    "exit": fill,
                    "reason": reason,
                    "structure_stop": protection / SCALE if protection else None,
                    "reference": reference,
                    "fraction": fraction,
                    "gross": gross * fraction,
                    "net": net * fraction,
                    "net_tick": tick * fraction,
                }
            )
            side = 0
            break
    return deals


def controls(day, rows, trend):
    index = {t: i // 5 for i, t in enumerate(rows.time)}
    baseline, ambiguous = replay_day(day, rows)

    def filtered(records):
        # V2 gates the original *transitions*. A rejected V1 leg stays
        # rejected until the next direction change, even if ER improves.
        selected = []
        for r in records:
            record = dict(zip(FIELDS, r))
            record["fraction"] = 1.0
            direction = 1 if record["side"] == "long" else -1
            selected.append((record, trend[index[record["entry_time"]]] == direction))
        gated = [
            {
                **r,
                "reason": "opposite_break" if r["reason"] == "reverse" else r["reason"],
            }
            for r, ok in selected
            if ok
        ]
        return {"V1": [r for r, _ in selected], "V2": gated}

    deals = filtered(baseline)
    alternative = (
        filtered(replay_day(day, rows, high_first=False)[0])
        if ambiguous
        else deals.copy()
    )
    return deals, alternative, ambiguous


def replay(day, rows):
    bars, tape = aggregate(rows)
    orders, trend, channel = signals(bars)
    deals, alternative, ambiguous = controls(day, rows, trend)
    for version in VERSIONS[2:]:
        key = "V4" if version.startswith("V6") else version
        deals[version] = simulate(version, orders[key], channel, tape, rows)
    return deals, alternative, ambiguous
