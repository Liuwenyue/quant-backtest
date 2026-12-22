"""Stop entries from completed 5m bars, executed on the subsequent 1m tape."""

from __future__ import annotations

from dataclasses import dataclass

from engine.constants import TICK_SIZE
from engine.costs import net_of_commission
from engine.fangfangtu_patterns import (
    CENT,
    SCALE,
    VERSIONS,
    aggregate,
    controls,
    outside,
    signals,
    size,
)
from engine.stress import adverse_gross

TIMED = (*VERSIONS, "V6_good", "V6_keep")


def trigger(price, side):
    """Strict one-cent stop beyond a positive quoted price."""
    if side == 1:
        return ((price + CENT - 1) // CENT + 1) * CENT
    return (price // CENT - 1) * CENT


def oriented_trigger(price, side):
    """Express a long or short stop in the oriented bar coordinates."""
    return trigger(price, 1) if side == 1 else -trigger(-price, -1)


@dataclass(frozen=True)
class Setup:
    side: int
    stop: int = 0
    first: int | None = None
    failed: int | None = None


@dataclass
class SecondEntry:
    side: int = 0
    peak: int = 0
    bottom: int = 0
    first: int | None = None
    first_low: int = 0
    failed: int | None = None

    def close(self, i, prev, bar, trend_before, trend_after):
        """Advance at the close of bar i. Return a plan valid only for i+1."""
        if not self.side:
            if trend_before and trend_after != -trend_before:
                a, b = prev.oriented(trend_before), bar.oriented(trend_before)
                if b.l < a.l and b.h <= a.h:
                    self.side, self.peak, self.bottom = trend_before, a.h, b.l
                    self.first = self.failed = None
            return None
        side = self.side
        a, b = prev.oriented(side), bar.oriented(side)
        self.bottom = min(self.bottom, b.l)
        crossed = b.h >= oriented_trigger(a.h, side)
        if trend_before == -side or trend_after == -side or b.h >= self.peak:
            self.side = 0
        elif self.first is None:
            if crossed:
                self.first, self.first_low = i, a.l
        elif self.failed is None:
            if b.l < self.first_low:
                self.failed = i
        elif crossed:
            # Consume an attempt even if flat-only or signal quality blocked trading.
            self.side = 0
        if self.side and self.failed is not None:
            return Setup(
                side, outside(side * self.bottom, -side), self.first, self.failed
            )
        return None


def good_signal(bar, side):
    b = bar.oriented(side)
    return b.c > b.o and 3 * (b.h - b.c) <= b.h - b.l


def plans(bars):
    orders, trend, channel = signals(bars, legacy_second=False)
    orders["V6_good"] = {}
    second = SecondEntry()
    for i in range(10, len(bars) - 1):
        plan = second.close(i, bars[i - 1], bars[i], trend[i], trend[i + 1])
        if plan:
            orders["V4"][i + 1] = plan
            if good_signal(bars[i], plan.side):
                orders["V6_good"][i + 1] = plan
    for v in ("V3", "V5"):
        orders[v] = {i: Setup(s.side) for i, s in orders[v].items()}
    return orders, channel, trend


def match(tape, start, side, price, stop, high_first, *, keep=False):
    """First barrier wins. The opening print takes precedence over both extremes."""
    for m in range(start, start + 5):
        op, high, low, _ = tape[m]
        if side * (op - price) >= 0:
            return "filled", m, op, False
        if not keep and side * (op - stop) <= 0:
            return "invalidated", m, None, False
        hit = high >= price if side == 1 else low <= price
        invalid = low <= stop if side == 1 else high >= stop
        if hit and (keep or not invalid or high_first == (side == 1)):
            return "filled", m, price, invalid
        if invalid and not keep:
            return "invalidated", m, None, hit
    return "expired", start + 4, None, False


def protective_stop(channel, side, structure):
    level = channel[0 if side == 1 else 1]
    if structure and side * (structure - level) >= 0:
        return structure, "structure"
    return level, "channel"


def submit(
    version, order, channel, bars, tape, times, i, high_first, *, wide_stop=False
):
    """Freeze the size and protection before matching a single order."""
    start = i * 5
    keep = version == "V6_keep"
    side = order.side
    structure = order.stop if version.startswith("V6") else 0
    if wide_stop:
        level_ch = channel[i][0 if side == 1 else 1]
        stop = (
            level_ch
            if not structure or side * (level_ch - structure) < 0
            else structure
        )
    else:
        stop, _ = protective_stop(channel[i], side, structure)
    extreme = bars[i - 1].h if side == 1 else bars[i - 1].l
    level = trigger(extreme, side)
    reference = level / SCALE
    risk_stop = stop if wide_stop else structure
    fraction = (
        size(reference, risk_stop / SCALE)
        if version in ("V6", "V6_good", "V6_keep")
        else 1.0
    )
    status, m, fill, ambiguous = match(
        tape, start, side, level, stop, high_first, keep=keep
    )
    detail = {
        "side": "long" if side == 1 else "short",
        "first_bar": times[5 * order.first] if order.first is not None else None,
        "failure_bar": times[5 * order.failed] if order.failed is not None else None,
        "signal_bar": times[start - 5],
        "valid_from": times[start],
        "valid_through": times[start + 4],
        "extreme": extreme / SCALE,
        "entry_stop": reference,
        "initial_stop": stop / SCALE,
        "structure_stop": structure / SCALE if structure else None,
        "fraction": fraction,
        "ambiguous": ambiguous,
    }
    record = dict(
        **detail,
        status=status,
        event_time=times[m],
        fill=fill / SCALE if fill is not None else None,
    )
    position = (
        None
        if fill is None
        else dict(**detail, entry_time=times[m], entry=fill / SCALE)
    )
    return record, position, m, level, structure


def simulate(version, orders, channel, bars, tape, times, *, high_first=True):
    trades, log = [], []
    position = None
    keep = version == "V6_keep"
    for i in range(10, len(bars)):
        start = i * 5
        m = start
        entered = position is None
        if position is None:
            order = orders.get(i)
            if not order:
                continue
            record, position, m, level, structure = submit(
                version, order, channel, bars, tape, times, i, high_first
            )
            log.append(record)
            if position is None:
                continue
            side = order.side
            entry = position["entry"]
            fraction = position["fraction"]
        stop, reason = protective_stop(channel[i], side, structure)
        for j in range(m, start + 5):
            op, high, low, close = tape[j]
            touched = low <= stop if side == 1 else high >= stop
            if keep and entered and j == m and side * (op - level) < 0:
                # With pre-entry cancellation disabled, a protective extreme
                # before the fill only matters if the close crosses back.
                if high_first != (side == 1):
                    touched = side * (close - stop) <= 0
                op = level
            if touched:
                exit_px = (min(op, stop) if side == 1 else max(op, stop)) / SCALE
            elif j == len(tape) - 1:
                reason, exit_px = "session_close", close / SCALE
            else:
                continue
            gross = adverse_gross(entry, exit_px, side, 0)
            tick = adverse_gross(entry, exit_px, side, TICK_SIZE)
            trades.append(
                dict(
                    **position,
                    exit_time=times[j],
                    exit=exit_px,
                    reason=reason,
                    gross=gross * fraction,
                    net=net_of_commission(gross) * fraction,
                    net_tick=net_of_commission(tick) * fraction,
                )
            )
            position = None
            break
    return trades, log


def replay(day, rows):
    bars, tape = aggregate(rows)
    orders, channel, trend = plans(bars)
    deals, alternative, count = controls(day, rows, trend)
    ambiguous = {"V1": count, "V2": count}
    journal = []
    times = rows.time.tolist()
    for version in TIMED[2:]:
        key = "V4" if version in ("V6_stop", "V6", "V6_keep") else version
        args = version, orders[key], channel, bars, tape, times
        deals[version], log = simulate(*args)
        journal.extend(dict(r, version=version) for r in log)
        ambiguous[version] = sum(r["ambiguous"] for r in log)
        if ambiguous[version]:
            alternative[version] = simulate(*args, high_first=False)[0]
    return deals, alternative, ambiguous, journal
