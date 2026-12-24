"""Strict-library Higher-Timeframe Swing Engine (15m / 1h / 1d) for Al Brooks & ICT.

Ports the exact frozen textbook rules from ``engine/brooks_library.py`` and
``engine/ict_2022_library.py`` to higher timeframes where multi-day / multi-week
swings dwarf transaction costs (1%-10% per trade vs 0.06% round-trip equity fee):

1. ``BROOKS_SWING_2R`` & ``BROOKS_SWING_RUNNER``:
   - Continuous signal-TF EMA20 + strictly completed HTF EMA20 (1h->Daily,
     1d->Weekly, 15m->Daily).
   - Always In direction (2 consecutive strong trend closes beyond EMA20 and
     confirmed 3-bar swing; cleared by 2 closes across EMA20).
   - Canonical H2/L2 2-leg pullback (< 20 bars, touches EMA20, >= 50% retrace,
     strong signal bar aligned with both signal EMA20 and HTF EMA20).
   - Stop entry 1 tick beyond signal bar (valid on immediately following bar
     only, with realistic adverse gap-open fills).
   - Structural stop 1 tick beyond pullback extreme; Actual Risk tightening
     (2 consecutive strong trend closes past entry); Premise Invalidation exit
     at next bar open (2 consecutive strong opposite closes across EMA20).
   - No breakeven stop (Ch. 33 p.2677, Ch. 36 p.2796).

2. ``ICT_SWING_1R``, ``ICT_SWING_2R``, & ``ICT_SWING_RUNNER``:
   - Strictly causal completed-HTF Bias (15m/1h -> completed Daily bars;
     1d -> completed Weekly bars): 3-bar HTF swing + MSS + IOF, Neutral = no trade.
   - Live unswept liquidity pools from completed HTF swings (PDH/PDL or PWH/PWL
     + unswept HTF 3-bar swings) and confirmed signal-TF 3-bar swings.
   - Sweep of unswept same-side pool -> confirmed 3-bar STH/STL MSS with
     displacement (body >= 50%) -> strict 3-bar FVG strictly in Discount/Premium
     of sweep-to-displacement dealing range.
   - Resting limit order at FVG near edge, auto-cancelled if opposing DOL is
     taken before fill or if HTF bias turns against/neutral.
   - Structural stop 2 ticks beyond c1/c2 extreme; target = nearest unswept
     opposing DOL meeting >= 1R / >= 2R (or structural opposing MSS runner).

All execution defaults to ``conservative=True`` (worst-case intra-bar stop-first
ordering and full gap-through stop fills) so results never carry optimistic
intra-bar bias.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from engine.fangfangtu_patterns import CENT, RISK, SCALE, Bar, outside, size
from engine.fangfangtu_timing import good_signal, oriented_trigger
from engine.ict_2022_library import daily_bias as htf_bias
from engine.swing_data import (
    ETF_SYMBOLS,
    FUTURES_SYMBOLS,
    STOCK_SYMBOLS_1D,
    STOCK_SYMBOLS_1H,
    fetch_yahoo_series,
    resample_rth_1m,
)
from engine.universe_eval import load_universe

EMA_ALPHA = 2.0 / 21.0
MAX_PULLBACK_BARS = 20
BROOKS_VARIANTS = ("BROOKS_SWING_2R", "BROOKS_SWING_RUNNER")
ICT_VARIANTS = ("ICT_SWING_1R", "ICT_SWING_2R", "ICT_SWING_RUNNER")
ALL_SWING_VARIANTS = (*BROOKS_VARIANTS, *ICT_VARIANTS)


def _df_to_bars(df: pd.DataFrame, timeframe: str) -> tuple[list[Bar], list[pd.Timestamp], list[str]]:
    clean = df[["open", "high", "low", "close"]].dropna()
    arr = np.rint(clean.to_numpy(float) * SCALE).astype("int64")
    bars = [Bar(int(o), int(h), int(l), int(c)) for o, h, l, c in arr]
    ts = list(clean.index)
    if timeframe == "1d":
        htf_keys = [f"{t.isocalendar().year}-W{t.isocalendar().week:02d}" for t in ts]
    else:
        htf_keys = [str(t.date()) for t in ts]
    return bars, ts, htf_keys


def _split_gap(prev_c: int, cur_o: int) -> bool:
    if prev_c <= 0:
        return False
    ratio = cur_o / prev_c
    return ratio < 0.55 or ratio > 1.80


def _record_trade(
    *,
    variant: str,
    symbol: str,
    timeframe: str,
    side: int,
    entry_ts: pd.Timestamp,
    exit_ts: pd.Timestamp,
    entry_o: int,
    stop_o: int,
    exit_o: int,
    target_o: int | None,
    reason: str,
    ambiguous: int,
    bars_held: int,
    cost_per_side: float,
    risk_budget: float = RISK,
) -> dict:
    entry_px = (side * entry_o) / SCALE
    stop_px = (side * stop_o) / SCALE
    exit_px = (side * exit_o) / SCALE
    target_px = (side * target_o) / SCALE if target_o is not None else None
    frac = min(1.0, (risk_budget / (abs(entry_px - stop_px) / entry_px))) if abs(entry_px - stop_px) > 0 else 0.0
    raw_gross = (exit_px / entry_px - 1.0) * side
    gross = raw_gross * frac
    net = (raw_gross - 2.0 * cost_per_side) * frac
    risk_px = abs(entry_px - stop_px)
    r_mult = ((exit_px - entry_px) * side / risk_px) if risk_px > 0 else 0.0
    return dict(
        version=variant,
        symbol=symbol,
        timeframe=timeframe,
        side="long" if side == 1 else "short",
        entry_time=str(entry_ts),
        exit_time=str(exit_ts),
        entry_date=str(entry_ts.date()),
        exit_date=str(exit_ts.date()),
        entry=entry_px,
        initial_stop=stop_px,
        exit=exit_px,
        target=target_px,
        reason=reason,
        ambiguous=ambiguous,
        bars_held=bars_held,
        fraction=frac,
        raw_gross=raw_gross,
        gross=gross,
        net=net,
        r_mult=r_mult,
    )


def simulate_brooks_swing(
    df: pd.DataFrame,
    symbol: str,
    timeframe: str,
    variant: str = "BROOKS_SWING_RUNNER",
    *,
    cost_per_side: float = 0.0003,
    conservative: bool = True,
    min_swing_pct: float = 0.005,
    start_date: str | None = None,
) -> list[dict]:
    """Causal multi-bar Al Brooks H2/L2 swing simulation."""
    if df.empty or len(df) < 30:
        return []
    bars, ts, htf_keys = _df_to_bars(df, timeframe)
    trades: list[dict] = []

    ema_main: float | None = None
    ema_htf: float | None = None
    cur_htf_key: str | None = None
    cur_htf_hi = cur_htf_lo = cur_htf_c = 0
    prev_htf_hi: int | None = None
    prev_htf_lo: int | None = None

    recent: list[Bar] = []
    last_sth: int | None = None
    last_stl: int | None = None
    ai_bias = 0
    contrary_ema = 0
    pb_origin = 0

    pb_side = 0
    pb_peak = pb_bottom = 0
    pb_legs = pb_bars = 0
    pb_falling = False
    pb_touched_ema = False

    pending: dict | None = None
    pos: dict | None = None

    def _reset_state():
        nonlocal ema_main, ema_htf, cur_htf_key, prev_htf_hi, prev_htf_lo
        nonlocal recent, last_sth, last_stl, ai_bias, contrary_ema, pb_origin
        nonlocal pb_side, pb_legs, pb_bars, pb_falling, pb_touched_ema, pending, pos
        ema_main = None
        ema_htf = None
        cur_htf_key = None
        prev_htf_hi = None
        prev_htf_lo = None
        recent = []
        last_sth = None
        last_stl = None
        ai_bias = 0
        contrary_ema = 0
        pb_origin = 0
        pb_side = 0
        pb_legs = 0
        pb_bars = 0
        pb_falling = False
        pb_touched_ema = False
        pending = None
        pos = None

    for i, b in enumerate(bars):
        # Defensive split-jump guard (never corrupt EMA or PnL across unadjusted splits)
        if i > 0 and _split_gap(bars[i - 1].c, b.o):
            if pos is not None:
                if start_date is None or str(pos["entry_ts"].date()) >= start_date:
                    trades.append(
                        _record_trade(
                            variant=variant, symbol=symbol, timeframe=timeframe,
                            side=pos["side"], entry_ts=pos["entry_ts"], exit_ts=ts[i - 1],
                            entry_o=pos["fill_o"], stop_o=pos["init_stop_o"],
                            exit_o=bars[i - 1].oriented(pos["side"]).c,
                            target_o=pos["target_o"], reason="split_reset",
                            ambiguous=pos["ambiguous"], bars_held=i - 1 - pos["entry_i"],
                            cost_per_side=cost_per_side,
                        )
                    )
            _reset_state()

        # Close out completed HTF bar strictly before bar i opens
        hk = htf_keys[i]
        if cur_htf_key is None:
            cur_htf_key = hk
            cur_htf_hi, cur_htf_lo, cur_htf_c = b.h, b.l, b.c
        elif hk != cur_htf_key:
            ema_htf = float(cur_htf_c) if ema_htf is None else ema_htf + EMA_ALPHA * (cur_htf_c - ema_htf)
            prev_htf_hi, prev_htf_lo = cur_htf_hi, cur_htf_lo
            cur_htf_key = hk
            cur_htf_hi, cur_htf_lo, cur_htf_c = b.h, b.l, b.c

        # Step A1: manage open position on bar i
        exited_this_bar = False
        if pos is not None:
            side = pos["side"]
            ob = b.oriented(side)
            exit_o = None
            reason = ""
            if pos["pending_exit"]:
                exit_o = ob.o
                reason = "premise_exit"
            elif ob.o <= pos["stop_o"]:
                exit_o = ob.o
                reason = "stop_gap"
            elif pos["target_o"] is not None and ob.o >= pos["target_o"]:
                exit_o = ob.o
                reason = "target_gap"
            else:
                hit_s = ob.l <= pos["stop_o"]
                hit_t = pos["target_o"] is not None and ob.h >= pos["target_o"]
                if hit_s and hit_t:
                    pos["ambiguous"] = 1
                    if conservative:
                        exit_o, reason = pos["stop_o"], "stop"
                    else:
                        exit_o, reason = pos["target_o"], "target"
                elif hit_s:
                    exit_o, reason = pos["stop_o"], "stop"
                elif hit_t:
                    exit_o, reason = pos["target_o"], "target"

            if exit_o is not None:
                if start_date is None or str(pos["entry_ts"].date()) >= start_date:
                    trades.append(
                        _record_trade(
                            variant=variant, symbol=symbol, timeframe=timeframe,
                            side=side, entry_ts=pos["entry_ts"], exit_ts=ts[i],
                            entry_o=pos["fill_o"], stop_o=pos["init_stop_o"],
                            exit_o=exit_o, target_o=pos["target_o"],
                            reason=reason, ambiguous=pos["ambiguous"],
                            bars_held=i - pos["entry_i"], cost_per_side=cost_per_side,
                        )
                    )
                pos = None
                exited_this_bar = True

        # Step A2: evaluate pending stop order (valid on bar i only)
        if pending is not None and pos is None and not exited_this_bar:
            side = pending["side"]
            trig_o = pending["trig_o"]
            stop_o = pending["stop_o"]
            ob = b.oriented(side)
            pending = None
            if ob.h >= trig_o:
                fill_o = max(ob.o, trig_o)  # realistic adverse gap-open fill
                risk_o = fill_o - stop_o
                if risk_o > 0:
                    target_o = (fill_o + 2 * risk_o) if variant == "BROOKS_SWING_2R" else None
                    # Check same-bar stop / target conservatively
                    hit_s = ob.l <= stop_o
                    hit_t = target_o is not None and ob.h >= target_o
                    if hit_s or hit_t:
                        amb = 1 if (ob.o < trig_o and hit_s) or (hit_s and hit_t) else 0
                        if hit_s and (conservative or not hit_t):
                            if start_date is None or str(ts[i].date()) >= start_date:
                                trades.append(
                                    _record_trade(
                                        variant=variant, symbol=symbol, timeframe=timeframe,
                                        side=side, entry_ts=ts[i], exit_ts=ts[i],
                                        entry_o=fill_o, stop_o=stop_o, exit_o=stop_o,
                                        target_o=target_o, reason="stop",
                                        ambiguous=amb, bars_held=0, cost_per_side=cost_per_side,
                                    )
                                )
                        elif hit_t and not conservative:
                            if start_date is None or str(ts[i].date()) >= start_date:
                                trades.append(
                                    _record_trade(
                                        variant=variant, symbol=symbol, timeframe=timeframe,
                                        side=side, entry_ts=ts[i], exit_ts=ts[i],
                                        entry_o=fill_o, stop_o=stop_o, exit_o=target_o,
                                        target_o=target_o, reason="target",
                                        ambiguous=amb, bars_held=0, cost_per_side=cost_per_side,
                                    )
                                )
                        else:
                            # Conservative: do not claim same-bar target fill on entry bar
                            pos = dict(
                                side=side, entry_i=i, entry_ts=ts[i], fill_o=fill_o,
                                init_stop_o=stop_o, stop_o=stop_o, target_o=target_o,
                                min_low_since=ob.l, tightened=False, pending_exit=False,
                                opp_ema_count=0, ambiguous=1,
                            )
                    else:
                        pos = dict(
                            side=side, entry_i=i, entry_ts=ts[i], fill_o=fill_o,
                            init_stop_o=stop_o, stop_o=stop_o, target_o=target_o,
                            min_low_since=ob.l, tightened=False, pending_exit=False,
                            opp_ema_count=0, ambiguous=0,
                        )
        else:
            pending = None

        # Step B: bar i has closed -> update HTF running bar, EMA20, swings, Always In
        cur_htf_hi = max(cur_htf_hi, b.h)
        cur_htf_lo = min(cur_htf_lo, b.l)
        cur_htf_c = b.c
        ema_main = float(b.c) if ema_main is None else ema_main + EMA_ALPHA * (b.c - ema_main)

        # Post-close trade management for open position (Actual Risk + Premise Invalidation)
        if pos is not None:
            side = pos["side"]
            ob = b.oriented(side)
            pos["min_low_since"] = min(pos["min_low_since"], ob.l)
            if not pos["tightened"] and i >= pos["entry_i"] + 2:
                b_prev, b_cur = bars[i - 1], b
                if (
                    good_signal(b_prev, side)
                    and good_signal(b_cur, side)
                    and b_cur.oriented(side).c > b_prev.oriented(side).c
                    and b_prev.oriented(side).c > pos["fill_o"]
                ):
                    actual_stop = outside(pos["min_low_since"], -1)
                    pos["stop_o"] = max(pos["stop_o"], actual_stop)
                    pos["tightened"] = True
            if i >= pos["entry_i"] + 1:
                if good_signal(b, -side) and side * (b.c - ema_main) < 0:
                    pos["opp_ema_count"] += 1
                    if pos["opp_ema_count"] >= 2:
                        pos["pending_exit"] = True
                else:
                    pos["opp_ema_count"] = 0

        recent.append(b)
        if len(recent) > 20:
            recent = recent[-20:]
        if len(recent) >= 3:
            b0, b1, b2 = recent[-3], recent[-2], recent[-1]
            if b1.h > b0.h and b1.h > b2.h:
                last_sth = b1.h
            if b1.l < b0.l and b1.l < b2.l:
                last_stl = b1.l

        if len(recent) >= 2:
            pa, pb = recent[-2], recent[-1]
            if (
                good_signal(pa, 1)
                and good_signal(pb, 1)
                and pb.c > pa.c
                and pb.c > ema_main
                and last_sth is not None
                and pb.c > last_sth
            ):
                if ai_bias != 1:
                    pb_origin = min(x.l for x in recent[-6:])
                ai_bias = 1
                contrary_ema = 0
            elif (
                good_signal(pa, -1)
                and good_signal(pb, -1)
                and pb.c < pa.c
                and pb.c < ema_main
                and last_stl is not None
                and pb.c < last_stl
            ):
                if ai_bias != -1:
                    pb_origin = -max(x.h for x in recent[-6:])
                ai_bias = -1
                contrary_ema = 0
        if ai_bias != 0:
            if ai_bias * (b.c - ema_main) < 0:
                contrary_ema += 1
                if contrary_ema >= 2:
                    ai_bias = 0
                    contrary_ema = 0
            else:
                contrary_ema = 0

        # Step C: advance H2/L2 pullback state and screen signal bar i
        if ai_bias == 0:
            pb_side = 0
        elif pb_side != ai_bias:
            pb_side = ai_bias
            ob = b.oriented(pb_side)
            pb_peak, pb_bottom = ob.h, ob.l
            pb_legs = pb_bars = 0
            pb_falling = False
            pb_touched_ema = ob.l <= pb_side * ema_main
        elif i >= 1:
            side = pb_side
            prev_o = bars[i - 1].oriented(side)
            cur_o = b.oriented(side)
            if cur_o.h > pb_peak:
                pb_peak, pb_bottom = cur_o.h, cur_o.l
                pb_legs = pb_bars = 0
                pb_falling = False
                pb_touched_ema = cur_o.l <= side * ema_main
            else:
                if pb_legs > 0 or cur_o.l < prev_o.l:
                    pb_bars += 1
                    if cur_o.l <= side * ema_main:
                        pb_touched_ema = True
                if cur_o.l < prev_o.l:
                    if not pb_falling:
                        pb_legs += 1
                        pb_falling = True
                    pb_bottom = min(pb_bottom, cur_o.l)
                elif cur_o.h > prev_o.h:
                    pb_falling = False

                htf_ok = ema_htf is not None and side * (b.c - ema_htf) > 0
                mid_leg = (pb_origin + pb_peak) / 2
                ret50_ok = pb_bottom <= mid_leg

                if (
                    i < len(bars) - 1
                    and pos is None
                    and pb_legs == 2
                    and pb_falling
                    and pb_bars < MAX_PULLBACK_BARS
                    and good_signal(b, side)
                    and side * (b.c - ema_main) > 0
                    and htf_ok
                    and pb_touched_ema
                    and ret50_ok
                ):
                    trig_o = oriented_trigger(cur_o.h, side)
                    stop_o = outside(pb_bottom, -1)
                    risk_o = trig_o - stop_o
                    # Obstacle room: prior HTF extreme if ahead
                    obs_ok = True
                    if prev_htf_hi is not None and prev_htf_lo is not None:
                        obs = side * (prev_htf_hi if side == 1 else prev_htf_lo)
                        if obs > cur_o.c and (obs - trig_o) < 2.0 * risk_o:
                            obs_ok = False
                    swing_ok = (2.0 * risk_o) >= min_swing_pct * abs(trig_o)
                    if risk_o > 0 and obs_ok and swing_ok:
                        pending = dict(side=side, trig_o=trig_o, stop_o=stop_o)
                        pb_legs = 3

    # Mark-to-market close any position still open at end of dataset
    if pos is not None:
        side = pos["side"]
        if start_date is None or str(pos["entry_ts"].date()) >= start_date:
            trades.append(
                _record_trade(
                    variant=variant, symbol=symbol, timeframe=timeframe,
                    side=side, entry_ts=pos["entry_ts"], exit_ts=ts[-1],
                    entry_o=pos["fill_o"], stop_o=pos["init_stop_o"],
                    exit_o=bars[-1].oriented(side).c, target_o=pos["target_o"],
                    reason="end_of_data", ambiguous=pos["ambiguous"],
                    bars_held=len(bars) - 1 - pos["entry_i"],
                    cost_per_side=cost_per_side,
                )
            )
    return trades


def simulate_ict_swing(
    df: pd.DataFrame,
    symbol: str,
    timeframe: str,
    variant: str = "ICT_SWING_1R",
    *,
    cost_per_side: float = 0.0003,
    conservative: bool = True,
    start_date: str | None = None,
) -> list[dict]:
    """Causal multi-bar ICT HTF-Bias + Liquidity Sweep + MSS + FVG in Discount/Premium."""
    if df.empty or len(df) < 30:
        return []
    bars, ts, htf_keys = _df_to_bars(df, timeframe)
    min_r = 2.0 if variant == "ICT_SWING_2R" else 1.0
    trades: list[dict] = []

    htf_hist: list[dict] = []
    cur_htf_key: str | None = None
    cur_htf_o = cur_htf_hi = cur_htf_lo = cur_htf_c = 0
    bias = 0
    up_htf_pools: list[int] = []
    dn_htf_pools: list[int] = []

    # Unswept signal-TF pools (raw price units)
    unswept_highs: list[int] = []
    unswept_lows: list[int] = []
    confirmed_sths: list[tuple[int, int]] = []  # (bar_idx, raw high)
    confirmed_stls: list[tuple[int, int]] = []  # (bar_idx, raw low)

    last_sweep_bar: int | None = None
    last_sweep_ext_o: int | None = None  # oriented low of sweep
    swept_mss_target_o: int | None = None

    active_order: dict | None = None
    pos: dict | None = None

    def _reset_all():
        nonlocal htf_hist, cur_htf_key, bias, up_htf_pools, dn_htf_pools
        nonlocal unswept_highs, unswept_lows, confirmed_sths, confirmed_stls
        nonlocal last_sweep_bar, last_sweep_ext_o, swept_mss_target_o, active_order, pos
        htf_hist = []
        cur_htf_key = None
        bias = 0
        up_htf_pools = []
        dn_htf_pools = []
        unswept_highs = []
        unswept_lows = []
        confirmed_sths = []
        confirmed_stls = []
        last_sweep_bar = None
        last_sweep_ext_o = None
        swept_mss_target_o = None
        active_order = None
        pos = None

    for i, b in enumerate(bars):
        if i > 0 and _split_gap(bars[i - 1].c, b.o):
            if pos is not None:
                if start_date is None or str(pos["entry_ts"].date()) >= start_date:
                    trades.append(
                        _record_trade(
                            variant=variant, symbol=symbol, timeframe=timeframe,
                            side=pos["side"], entry_ts=pos["entry_ts"], exit_ts=ts[i - 1],
                            entry_o=pos["fill_o"], stop_o=pos["init_stop_o"],
                            exit_o=bars[i - 1].oriented(pos["side"]).c,
                            target_o=pos["target_o"], reason="split_reset",
                            ambiguous=pos["ambiguous"], bars_held=i - 1 - pos["entry_i"],
                            cost_per_side=cost_per_side,
                        )
                    )
            _reset_all()

        # Close completed HTF bar strictly before bar i opens
        hk = htf_keys[i]
        if cur_htf_key is None:
            cur_htf_key = hk
            cur_htf_o, cur_htf_hi, cur_htf_lo, cur_htf_c = b.o, b.h, b.l, b.c
        elif hk != cur_htf_key:
            htf_hist.append(dict(o=cur_htf_o, h=cur_htf_hi, l=cur_htf_lo, c=cur_htf_c))
            old_bias = bias
            bias, up_htf_pools, dn_htf_pools = htf_bias(htf_hist)
            # Add newly completed HTF high/low into live unswept pools
            unswept_highs.append(cur_htf_hi)
            unswept_lows.append(cur_htf_lo)
            # Cap pool lists to recent 60 levels for speed
            unswept_highs = unswept_highs[-60:]
            unswept_lows = unswept_lows[-60:]
            if bias != old_bias:
                last_sweep_bar = None
                last_sweep_ext_o = None
                swept_mss_target_o = None
                if active_order is not None and active_order["side"] != bias:
                    active_order = None
            cur_htf_key = hk
            cur_htf_o, cur_htf_hi, cur_htf_lo, cur_htf_c = b.o, b.h, b.l, b.c

        # Step A1: manage open position on bar i
        exited_this_bar = False
        if pos is not None:
            side = pos["side"]
            ob = b.oriented(side)
            exit_o = None
            reason = ""
            if pos["pending_exit"]:
                exit_o, reason = ob.o, "opp_mss_exit"
            elif ob.o <= pos["stop_o"]:
                exit_o, reason = ob.o, "stop_gap"
            elif pos["target_o"] is not None and ob.o >= pos["target_o"]:
                exit_o, reason = ob.o, "target_gap"
            else:
                hit_s = ob.l <= pos["stop_o"]
                hit_t = pos["target_o"] is not None and ob.h >= pos["target_o"]
                if hit_s and hit_t:
                    pos["ambiguous"] = 1
                    exit_o, reason = (pos["stop_o"], "stop") if conservative else (pos["target_o"], "target")
                elif hit_s:
                    exit_o, reason = pos["stop_o"], "stop"
                elif hit_t:
                    exit_o, reason = pos["target_o"], "target"

            if exit_o is not None:
                if start_date is None or str(pos["entry_ts"].date()) >= start_date:
                    trades.append(
                        _record_trade(
                            variant=variant, symbol=symbol, timeframe=timeframe,
                            side=side, entry_ts=pos["entry_ts"], exit_ts=ts[i],
                            entry_o=pos["fill_o"], stop_o=pos["init_stop_o"],
                            exit_o=exit_o, target_o=pos["target_o"],
                            reason=reason, ambiguous=pos["ambiguous"],
                            bars_held=i - pos["entry_i"], cost_per_side=cost_per_side,
                        )
                    )
                pos = None
                exited_this_bar = True

        # Step A2: evaluate resting FVG limit order on bar i
        if active_order is not None and pos is None and not exited_this_bar:
            side = active_order["side"]
            entry_o = active_order["entry_o"]
            stop_o = active_order["stop_o"]
            dol_o = active_order["dol_o"]
            target_o = None if variant == "ICT_SWING_RUNNER" else dol_o
            ob = b.oriented(side)

            # Cancel if DOL swept before fill
            if ob.o >= dol_o or (ob.h >= dol_o and ob.l > entry_o):
                active_order = None
            elif ob.l <= entry_o:
                active_order = None
                if ob.o <= stop_o:
                    # Gapped straight past structural stop -> record conservative gap loss from entry_o to ob.o
                    if start_date is None or str(ts[i].date()) >= start_date:
                        trades.append(
                            _record_trade(
                                variant=variant, symbol=symbol, timeframe=timeframe,
                                side=side, entry_ts=ts[i], exit_ts=ts[i],
                                entry_o=entry_o, stop_o=stop_o, exit_o=ob.o,
                                target_o=target_o, reason="stop_gap",
                                ambiguous=0, bars_held=0, cost_per_side=cost_per_side,
                            )
                        )
                else:
                    fill_o = min(ob.o, entry_o)
                    hit_s = ob.l <= stop_o
                    hit_t = target_o is not None and ob.h >= target_o
                    if hit_s and (conservative or not hit_t):
                        if start_date is None or str(ts[i].date()) >= start_date:
                            trades.append(
                                _record_trade(
                                    variant=variant, symbol=symbol, timeframe=timeframe,
                                    side=side, entry_ts=ts[i], exit_ts=ts[i],
                                    entry_o=fill_o, stop_o=stop_o, exit_o=stop_o,
                                    target_o=target_o, reason="stop",
                                    ambiguous=1 if hit_t else 0, bars_held=0,
                                    cost_per_side=cost_per_side,
                                )
                            )
                    elif hit_t and not conservative:
                        if start_date is None or str(ts[i].date()) >= start_date:
                            trades.append(
                                _record_trade(
                                    variant=variant, symbol=symbol, timeframe=timeframe,
                                    side=side, entry_ts=ts[i], exit_ts=ts[i],
                                    entry_o=fill_o, stop_o=stop_o, exit_o=target_o,
                                    target_o=target_o, reason="target",
                                    ambiguous=1, bars_held=0, cost_per_side=cost_per_side,
                                )
                            )
                    else:
                        pos = dict(
                            side=side, entry_i=i, entry_ts=ts[i], fill_o=fill_o,
                            init_stop_o=stop_o, stop_o=stop_o, target_o=target_o,
                            pending_exit=False, ambiguous=1 if hit_t else 0,
                        )

        # Step B: bar i has closed -> update HTF running bar, signal-TF 3-bar swings & sweeps
        cur_htf_hi = max(cur_htf_hi, b.h)
        cur_htf_lo = min(cur_htf_lo, b.l)
        cur_htf_c = b.c

        # Confirm 3-bar swing at bar i - 1
        if i >= 2:
            b0, b1, b2 = bars[i - 2], bars[i - 1], b
            if b1.h > b0.h and b1.h > b2.h:
                confirmed_sths.append((i - 1, b1.h))
                unswept_highs.append(b1.h)
            if b1.l < b0.l and b1.l < b2.l:
                confirmed_stls.append((i - 1, b1.l))
                unswept_lows.append(b1.l)

        # Runner opposing MSS exit check at bar i close
        if pos is not None and variant == "ICT_SWING_RUNNER" and i > pos["entry_i"]:
            side = pos["side"]
            ob = b.oriented(side)
            opp_disp = ob.c < ob.o and 2 * (ob.o - ob.c) >= (ob.h - ob.l)
            if opp_disp:
                if side == 1 and confirmed_stls:
                    last_stl_val = confirmed_stls[-1][1]
                    if b.c < last_stl_val:
                        pos["pending_exit"] = True
                elif side == -1 and confirmed_sths:
                    last_sth_val = confirmed_sths[-1][1]
                    if b.c > last_sth_val:
                        pos["pending_exit"] = True

        # Update unswept pools and detect bias-aligned liquidity sweep
        swept_low_any = any(b.l < p for p in unswept_lows)
        swept_high_any = any(b.h > p for p in unswept_highs)
        unswept_lows = [p for p in unswept_lows if p < b.l]
        unswept_highs = [p for p in unswept_highs if p > b.h]

        if bias == 1:
            ob = b.oriented(1)
            if swept_low_any:
                last_sweep_bar = i
                last_sweep_ext_o = ob.l
                priors = [h for idx_s, h in confirmed_sths if idx_s < i and h > ob.l]
                swept_mss_target_o = priors[-1] if priors else None
            elif last_sweep_bar is not None and ob.l < last_sweep_ext_o:
                last_sweep_ext_o = ob.l
        elif bias == -1:
            ob = b.oriented(-1)
            if swept_high_any:
                last_sweep_bar = i
                last_sweep_ext_o = ob.l  # = -b.h
                priors = [-l for idx_s, l in confirmed_stls if idx_s < i and (-l) > ob.l]
                swept_mss_target_o = priors[-1] if priors else None
            elif last_sweep_bar is not None and ob.l < last_sweep_ext_o:
                last_sweep_ext_o = ob.l

        # Step C: check MSS + Displacement + FVG in Discount/Premium at bar i
        if (
            bias != 0
            and pos is None
            and active_order is None
            and i >= 2
            and last_sweep_bar is not None
            and swept_mss_target_o is not None
            and (i - 1) > last_sweep_bar
        ):
            side = bias
            u = i - 1
            c1, c2, c3 = bars[u - 1].oriented(side), bars[u].oriented(side), b.oriented(side)
            disp_ok = (
                c2.c > c2.o
                and 2 * (c2.c - c2.o) >= (c2.h - c2.l)
                and c2.c > swept_mss_target_o
            )
            fvg_ok = c1.h < c3.l
            if disp_ok and fvg_ok:
                entry_o = c3.l
                stop_o = min(c1.l, c2.l) - 2 * CENT
                risk_o = entry_o - stop_o
                dr_hi = max(bars[k].oriented(side).h for k in range(last_sweep_bar, i + 1))
                dr_eq = (last_sweep_ext_o + dr_hi) / 2
                # Opposing unswept liquidity pools (both HTF and signal-TF)
                if side == 1:
                    raw_opp = list(set(unswept_highs + up_htf_pools))
                    opp_o = [p for p in raw_opp if p > entry_o]
                else:
                    raw_opp = list(set(unswept_lows + dn_htf_pools))
                    opp_o = [-p for p in raw_opp if (-p) > entry_o]
                valid_targets = [p for p in opp_o if (p - entry_o) >= min_r * risk_o]
                if risk_o > 0 and entry_o < dr_eq and valid_targets:
                    active_order = dict(
                        side=side,
                        entry_o=entry_o,
                        stop_o=stop_o,
                        dol_o=min(valid_targets),
                    )
                    # Consume sweep so we don't re-trigger on stale sweep
                    last_sweep_bar = None
                    swept_mss_target_o = None

    if pos is not None:
        side = pos["side"]
        if start_date is None or str(pos["entry_ts"].date()) >= start_date:
            trades.append(
                _record_trade(
                    variant=variant, symbol=symbol, timeframe=timeframe,
                    side=side, entry_ts=pos["entry_ts"], exit_ts=ts[-1],
                    entry_o=pos["fill_o"], stop_o=pos["init_stop_o"],
                    exit_o=bars[-1].oriented(side).c, target_o=pos["target_o"],
                    reason="end_of_data", ambiguous=pos["ambiguous"],
                    bars_held=len(bars) - 1 - pos["entry_i"],
                    cost_per_side=cost_per_side,
                )
            )
    return trades


def summarize_swing_portfolio(
    trades_df: pd.DataFrame,
    start_date: str,
    end_date: str,
    *,
    max_slots: int = 5,
    risk_per_trade: float = 0.01,
    max_gross: float = 1.0,
    cost_per_side: float = 0.0003,
) -> dict:
    """Strictly causal pooled multi-day portfolio simulator (zero margin leverage at max_gross=1.0)."""
    dates = pd.bdate_range(start_date, end_date).strftime("%Y-%m-%d").tolist()
    if trades_df.empty or not dates:
        return dict(
            taken=0, skipped=0, wins=0, win_rate=0.0, avg_raw_bp=0.0, avg_r=0.0,
            total_net=0.0, cagr=0.0, max_dd=0.0, sharpe=0.0, ex_top1=0.0, ex_top3=0.0,
            ambiguous=0, avg_bars=0.0,
        )

    ordered = trades_df.sort_values(["entry_time", "symbol", "version"]).reset_index(drop=True)
    open_pos: list[tuple[str, float]] = []  # (exit_time, notional)
    exit_pnl_by_date: dict[str, float] = {d: 0.0 for d in dates}
    taken_records: list[tuple[str, float, float, float, int, int]] = []
    skipped = 0

    for row in ordered.itertuples():
        open_pos = [(et, n) for et, n in open_pos if et > row.entry_time]
        if len(open_pos) >= max_slots:
            skipped += 1
            continue
        used = sum(n for _, n in open_pos)
        rem = max_gross - used
        if rem <= 1e-9:
            skipped += 1
            continue
        stop_pct = abs(row.entry - row.initial_stop) / row.entry
        if stop_pct <= 0:
            continue
        slot_cap = max_gross / max_slots
        notional = min(risk_per_trade / stop_pct, slot_cap, rem)
        net_pnl = (row.raw_gross - 2.0 * cost_per_side) * notional
        open_pos.append((row.exit_time, notional))
        d_exit = row.exit_date
        if d_exit not in exit_pnl_by_date:
            # Map weekend/holiday exit to nearest date in range
            d_exit = min(dates, key=lambda x: abs(pd.Timestamp(x) - pd.Timestamp(row.exit_date)))
        exit_pnl_by_date[d_exit] += net_pnl
        taken_records.append((d_exit, net_pnl, row.raw_gross, row.r_mult, row.ambiguous, row.bars_held))

    rets = np.array([exit_pnl_by_date[d] for d in dates], dtype=float)
    nav = np.cumprod(1.0 + rets)
    peak = np.maximum(np.maximum.accumulate(nav), 1.0)
    max_dd = float(np.max(1.0 - nav / peak)) if len(nav) else 0.0
    total_net = float(nav[-1] - 1.0) if len(nav) else 0.0
    years = max(len(dates) / 252.0, 1e-6)
    cagr = float((1.0 + total_net) ** (1.0 / years) - 1.0) if (1.0 + total_net) > 0 else -1.0
    std = float(np.std(rets, ddof=1)) if len(rets) > 1 else 0.0
    sharpe = (float(np.mean(rets)) / std * np.sqrt(252)) if std > 0 else 0.0

    taken = len(taken_records)
    wins = sum(1 for r in taken_records if r[1] > 0)

    def _ex_top(k: int) -> float:
        if taken <= k:
            return 0.0
        drop = set(sorted(range(taken), key=lambda idx: taken_records[idx][1], reverse=True)[:k])
        d_map = {d: 0.0 for d in dates}
        for idx, rec in enumerate(taken_records):
            if idx not in drop:
                d_map[rec[0]] += rec[1]
        arr = np.array([d_map[d] for d in dates], dtype=float)
        return float(np.prod(1.0 + arr) - 1.0)

    return dict(
        taken=taken,
        skipped=skipped,
        wins=wins,
        win_rate=(wins / taken) if taken else 0.0,
        avg_raw_bp=float(np.mean([r[2] for r in taken_records]) * 10000) if taken else 0.0,
        avg_r=float(np.mean([r[3] for r in taken_records])) if taken else 0.0,
        total_net=total_net,
        cagr=cagr,
        max_dd=max_dd,
        sharpe=sharpe,
        ex_top1=_ex_top(1),
        ex_top3=_ex_top(3),
        ambiguous=sum(r[4] for r in taken_records),
        avg_bars=float(np.mean([r[5] for r in taken_records])) if taken else 0.0,
    )


def run_all_experiments(
    swing_cache: Path = Path("results/swing-cache"),
    fft_cache: Path = Path("results/fft-cache"),
    out_dir: Path = Path("results/swing-eval"),
) -> pd.DataFrame:
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    rows = []
    all_trades_parts = []

    def _eval_group(
        exp_name: str,
        timeframe: str,
        series_map: dict[str, pd.DataFrame],
        eval_start: str,
        eval_end: str,
        cost_list: list[tuple[str, float]],
        max_slots: int = 5,
        risk_per_trade: float = 0.01,
    ):
        for v in ALL_SWING_VARIANTS:
            tr_list = []
            for sym, df in series_map.items():
                if v in BROOKS_VARIANTS:
                    tr_list.extend(
                        simulate_brooks_swing(
                            df, sym, timeframe, v,
                            cost_per_side=0.0003, conservative=True,
                            min_swing_pct=0.005, start_date=eval_start,
                        )
                    )
                else:
                    tr_list.extend(
                        simulate_ict_swing(
                            df, sym, timeframe, v,
                            cost_per_side=0.0003, conservative=True,
                            start_date=eval_start,
                        )
                    )
            tdf = pd.DataFrame(tr_list)
            if not tdf.empty:
                tdf = tdf[tdf["entry_date"] <= eval_end].copy()
                tdf["experiment"] = exp_name
                all_trades_parts.append(tdf)
            for fee_label, fee in cost_list:
                st = summarize_swing_portfolio(
                    tdf, eval_start, eval_end,
                    max_slots=max_slots, risk_per_trade=risk_per_trade,
                    max_gross=1.0, cost_per_side=fee,
                )
                st.update(experiment=exp_name, timeframe=timeframe, version=v, fee=fee_label)
                rows.append(st)

        # Also evaluate combined ICT_SWING_1R + BROOKS_SWING_RUNNER pooled portfolio
        comb_parts = [
            p.drop(columns=["target"], errors="ignore")
            for p in all_trades_parts
            if not p.empty
            and p["experiment"].iat[0] == exp_name
            and p["version"].iat[0] in ("ICT_SWING_1R", "BROOKS_SWING_RUNNER")
        ]
        comb_df = pd.concat(comb_parts, ignore_index=True) if comb_parts else pd.DataFrame()
        for fee_label, fee in cost_list:
            st = summarize_swing_portfolio(
                comb_df, eval_start, eval_end,
                max_slots=max_slots, risk_per_trade=risk_per_trade,
                max_gross=1.0, cost_per_side=fee,
            )
            st.update(experiment=exp_name, timeframe=timeframe, version="COMBINED_ICT1R_BROOKS", fee=fee_label)
            rows.append(st)

    # Experiment 1: Cached 1m resampled to 15m & 60m across history_11 (2022-08..2024-08) & bridge_18 (2024-08..2025-03)
    print("=== Exp 1: Cached 1m resampled to 15m & 60m (history_11 & bridge_18) ===", flush=True)
    for u_name, u_start, u_end in [
        ("history_11", "2022-08-02", "2024-08-19"),
        ("bridge_18", "2024-08-20", "2025-03-27"),
    ]:
        frames, _ = load_universe(u_name, fft_cache)
        for mins, tf_label in [(15, "15m"), (60, "60m")]:
            smap = {sym: resample_rth_1m(df, mins) for sym, df in frames}
            _eval_group(
                f"{u_name}_{tf_label}", tf_label, smap, u_start, u_end,
                [("3bp", 0.0003), ("0.5bp", 0.00005)],
                max_slots=5, risk_per_trade=0.01,
            )

    # Experiment 2: Yahoo 2-Year 1h (2024-12..2026-12) on Futures (ES/NQ/YM/RTY/GC/CL), ETFs, Mega-cap Stocks
    print("=== Exp 2: Yahoo 2-Year 1h (Futures, ETFs, Stocks) ===", flush=True)
    fut_1h = {s: fetch_yahoo_series(s, "1h", "2y", swing_cache) for s in FUTURES_SYMBOLS}
    etf_1h = {s: fetch_yahoo_series(s, "1h", "2y", swing_cache) for s in ETF_SYMBOLS}
    stk_1h = {s: fetch_yahoo_series(s, "1h", "2y", swing_cache) for s in STOCK_SYMBOLS_1H}
    _eval_group("futures_6_1h_2y", "1h", fut_1h, "2025-01-15", "2026-12-23", [("0.5bp", 0.00005), ("3bp", 0.0003)], max_slots=4, risk_per_trade=0.01)
    _eval_group("futures_esnq_1h_2y", "1h", {k: fut_1h[k] for k in ("ES=F", "NQ=F")}, "2025-01-15", "2026-12-23", [("0.5bp", 0.00005)], max_slots=2, risk_per_trade=0.01)
    _eval_group("etfs_8_1h_2y", "1h", etf_1h, "2025-01-15", "2026-12-23", [("3bp", 0.0003), ("0.5bp", 0.00005)], max_slots=4, risk_per_trade=0.01)
    _eval_group("stocks_12_1h_2y", "1h", stk_1h, "2025-01-15", "2026-12-23", [("3bp", 0.0003), ("0.5bp", 0.00005)], max_slots=5, risk_per_trade=0.01)

    # Experiment 3: Yahoo 10-Year Daily (1d, 2017-01..2026-12, split into Early 2017-2021 & Recent OOS 2022-2026!)
    print("=== Exp 3: Yahoo 10-Year Daily Swing (2017-2026, Full + 2017-2021 vs 2022-2026 OOS) ===", flush=True)
    fut_1d = {s: fetch_yahoo_series(s, "1d", "10y", swing_cache) for s in FUTURES_SYMBOLS}
    etf_1d = {s: fetch_yahoo_series(s, "1d", "10y", swing_cache) for s in ETF_SYMBOLS}
    stk_1d = {s: fetch_yahoo_series(s, "1d", "10y", swing_cache) for s in STOCK_SYMBOLS_1D}

    for label, smap, fee_list, slots in [
        ("futures_6_1d", fut_1d, [("0.5bp", 0.00005), ("3bp", 0.0003)], 4),
        ("etfs_8_1d", etf_1d, [("3bp", 0.0003), ("0.5bp", 0.00005)], 4),
        ("stocks_24_1d", stk_1d, [("3bp", 0.0003), ("0.5bp", 0.00005)], 5),
    ]:
        _eval_group(f"{label}_10y", "1d", smap, "2017-06-01", "2026-12-23", fee_list, max_slots=slots, risk_per_trade=0.01)
        _eval_group(f"{label}_17_21", "1d", smap, "2017-06-01", "2021-12-31", fee_list[:1], max_slots=slots, risk_per_trade=0.01)
        _eval_group(f"{label}_22_26_oos", "1d", smap, "2022-01-03", "2026-12-23", fee_list[:1], max_slots=slots, risk_per_trade=0.01)

    summary_df = pd.DataFrame(rows)
    summary_df.to_csv(out_dir / "swing_summary.csv", index=False)
    if all_trades_parts:
        pd.concat(all_trades_parts, ignore_index=True).to_csv(out_dir / "swing_trades.csv", index=False)

    cols = ["experiment", "version", "fee", "taken", "win_rate", "avg_raw_bp", "avg_r", "total_net", "cagr", "max_dd", "sharpe", "ex_top1", "ambiguous"]
    print("\n=== Swing Evaluation Summary ===")
    print(summary_df[cols].to_string(index=False, float_format=lambda x: f"{x:.4f}"))
    return summary_df


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--swing-cache", type=Path, default=Path("results/swing-cache"))
    parser.add_argument("--fft-cache", type=Path, default=Path("results/fft-cache"))
    parser.add_argument("--out", type=Path, default=Path("results/swing-eval"))
    args = parser.parse_args()
    run_all_experiments(args.swing_cache, args.fft_cache, args.out)
