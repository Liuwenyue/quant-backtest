"""Strict Al Brooks courseware-only strategy on the frozen panels.

Every trading rule traces directly to the distilled Al Brooks Price Action
courseware (``fangfangtu-price-action/references/course/``, 36 chapters,
2,819 WPS pages) with zero V1-V15 iterative backtest thresholds (no
``regime()`` efficiency 0.4, no 12-bar magic window, no 10-bar channel
override, no daily EMA20 reset, no ``climax`` 5x formula, no breakeven stop):

1. Continuous Cross-Session 20-EMA on M5 and 60-Min (Ch. 13 p.803-828,
   Ch. 16 p.1006-1007, p.359-361, p.2664): EMA20 (alpha = 2/21) carries
   continuously across adjacent sessions and resets only on panel gaps.
   Trades require 60-min continuous EMA20 alignment.
2. Always In Direction (Ch. 13 p.803-828): two consecutive strong trend
   closes (Ch. 8 p.414-423, closing in the directional outer third) closing
   further on the trend side of M5 EMA20 and breaking a confirmed 3-bar swing
   extreme; cleared by two consecutive closes across M5 EMA20.
3. Canonical H2 / L2 Two-Leg Pullback (Ch. 9 p.520-544):
   - Minimum pullback = strict breach of prior bar extreme (p.520).
   - Pullback lasting >= 20 bars is treated as a trading range (p.524).
   - New trend extreme resets the pullback count (p.574).
   - Pullback reaches M5 EMA20 (Ch. 16 p.1006-1007) AND >= 50% retracement
     of the prior trend leg (Ch. 30 p.2334, p.2370).
   - Avoid buying the top third / selling the bottom third of the session
     range (Ch. 30 p.2341, Ch. 31 p.2415).
   - Strong signal bar closing in its directional outer third on the trend
     side of M5 EMA20 (Ch. 8 p.414-423).
4. Stop Entry 1 Tick Beyond Signal Bar (Ch. 32 p.2502, p.2530, p.2537):
   valid only on the immediately following five-minute bar (Ch. 9 p.536).
5. Structural Protective Stop (Ch. 33 p.2565, p.2650, Ch. 34 p.2699):
   one cent beyond the pullback extreme, sized with the repository's 0.5%
   risk budget (``size()``) for apples-to-apples comparison with V15 and
   ``ICT_LIB``.
6. Trader's Equation, 2R Obstacle Room & Minimum Swing Size (Ch. 19
   p.1614-1617, Ch. 30 p.2310-2311, Ch. 31 p.2425-2426):
   - Room to nearest opposing major obstacle (PDH/PDL or session extreme)
     must be >= 2R when an obstacle lies ahead (p.2425, p.2698).
   - Minimum 2R swing move >= 0.5% of stock price ("$0.50 on a $100 stock",
     verbatim p.2426).
7. Trade Management — Three Pure Courseware Variants (no breakeven stop per
   Ch. 33 p.2677 and Ch. 36 p.2796):
   - ``BROOKS_2R_PURE``: fixed 2R target + structural stop (p.2804).
   - ``BROOKS_2R_MGMT``: fixed 2R target + Actual Risk stop tightening
     (Ch. 34 p.2700) + Premise Invalidation exit on two consecutive strong
     opposite closes across continuous M5 EMA20 (Ch. 36 p.2789-2790).
   - ``BROOKS_RUNNER``: full trend runner (no 2R cap) + Actual Risk stop
     tightening + Premise Invalidation exit to session close (Ch. 36
     p.2789-2817).

Named outside ``fangfangtu*.py`` so the frozen V15 pipeline and its SHA-256
lock remain completely untouched.
"""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass
from pathlib import Path

import pandas as pd

from engine.constants import TICK_SIZE
from engine.costs import net_of_commission
from engine.fangfangtu_compare import load_panel, session_rows, summarize
from engine.fangfangtu_patterns import CENT, SCALE, Bar, aggregate, outside, size
from engine.fangfangtu_schema import as_table
from engine.fangfangtu_timing import good_signal, oriented_trigger
from engine.stress import adverse_gross

VERSION = "BROOKS_RUNNER"
VARIANTS = ("BROOKS_2R_PURE", "BROOKS_2R_MGMT", "BROOKS_RUNNER")
PANEL_ORDER = (
    "july",
    "history",
    "bridge",
    "november",
    "early_nov",
    "recent",
    "validation",
)
# Verbatim courseware constants:
EMA_ALPHA = 2 / 21  # 20-period EMA (Ch. 13, Ch. 16)
H1_BARS = 12  # 60-minute bar = 12 five-minute bars (p.359-361, p.2664)
MAX_PULLBACK_BARS = 20  # >= 20 bars = trading range (Ch. 9 p.524)
MIN_ROOM_R = 2.0  # swing trades require >= 2x risk (Ch. 31 p.2425, p.2698)
MIN_SWING_PCT = 0.005  # $0.50 on $100 stock = 0.5% minimum swing (Ch. 31 p.2426)

TRADE_FIELDS = [
    "version",
    "symbol",
    "date",
    "side",
    "status",
    "signal_bar",
    "valid_from",
    "entry_time",
    "entry",
    "exit_time",
    "exit",
    "reason",
    "exit_model",
    "trigger",
    "initial_stop",
    "target",
    "fraction",
    "ambiguous",
    "gross",
    "net",
    "net_tick",
]
ORDER_FIELDS = [
    "symbol",
    "date",
    "side",
    "status",
    "signal_bar",
    "valid_from",
    "entry_time",
    "entry",
    "exit_time",
    "exit",
    "reason",
    "exit_model",
    "trigger",
    "initial_stop",
    "target",
    "fraction",
    "ambiguous",
    "gross",
    "net",
    "net_tick",
]


@dataclass
class CrossSessionState:
    """Strictly causal cross-session state (continuous M5 & 60m EMA20, swings, PDH/PDL)."""

    ema5: float | None = None
    ema60: float | None = None
    h1_buf: list[Bar] | None = None
    ai_bias: int = 0
    contrary_ema: int = 0
    recent_bars: list[Bar] | None = None
    last_sth: int | None = None
    last_stl: int | None = None
    pb_origin: int = 0
    pdh: int | None = None
    pdl: int | None = None

    def copy(self) -> CrossSessionState:
        return CrossSessionState(
            ema5=self.ema5,
            ema60=self.ema60,
            h1_buf=list(self.h1_buf) if self.h1_buf else [],
            ai_bias=self.ai_bias,
            contrary_ema=self.contrary_ema,
            recent_bars=list(self.recent_bars) if self.recent_bars else [],
            last_sth=self.last_sth,
            last_stl=self.last_stl,
            pb_origin=self.pb_origin,
            pdh=self.pdh,
            pdl=self.pdl,
        )


def _match_stop_order(tape, start: int, side: int, trig_o: int, stop_o: int, *, high_first: bool):
    """Match a stop order during the 5 minutes of the activation bar."""
    for m in range(start, start + 5):
        op, hi, lo, _ = tape[m]
        op_o = side * op
        if op_o >= trig_o:
            return "filled", m, op_o
        if op_o <= stop_o:
            return "invalidated", m, None
        hit = (hi >= trig_o) if side == 1 else (lo <= -trig_o)
        inv = (lo <= stop_o) if side == 1 else (hi >= -stop_o)
        if hit and (not inv or high_first == (side == 1)):
            return "filled", m, trig_o
        if inv:
            return "invalidated", m, None
    return "expired", start + 4, None


def _manage_exit(
    side: int,
    filled_m: int,
    fill_o: int,
    trig_o: int,
    stop_o: int,
    bars: list[Bar],
    tape,
    ema5_before_fill_bar: float | None,
    variant: str,
    *,
    high_first: bool,
):
    """Simulate minute-by-minute trade management after fill.

    All 5-minute management decisions strictly read completed bars ``< cur_b``
    and the continuous M5 EMA20 up to ``cur_b - 1``.
    """
    init_b = filled_m // 5
    tmp_ema = ema5_before_fill_bar
    fut_emas: list[float] = []
    for jb in range(init_b, len(bars)):
        tmp_ema = (
            float(bars[jb].c)
            if tmp_ema is None
            else tmp_ema + EMA_ALPHA * (bars[jb].c - tmp_ema)
        )
        fut_emas.append(tmp_ema)

    init_risk = trig_o - stop_o
    target_o = fill_o + round(MIN_ROOM_R * init_risk)
    use_mgmt = variant in ("BROOKS_2R_MGMT", "BROOKS_RUNNER")
    use_2r_cap = variant in ("BROOKS_2R_PURE", "BROOKS_2R_MGMT")
    guarded = stop_o
    stop_reason = "stop"
    ar_done = False
    exit_m, exit_px, reason = len(tape) - 1, tape[-1][3], "session_close"

    for k in range(filled_m, len(tape)):
        op, hi, lo, cl = tape[k]
        op_o = side * op
        cur_b = k // 5
        if use_mgmt and k % 5 == 0 and cur_b > init_b:
            # Ch. 34 p.2700: Actual Risk stop tightening after two strong
            # consecutive trend closes advancing beyond entry.
            if not ar_done and cur_b >= init_b + 2:
                ab = bars[cur_b - 2].oriented(side)
                bb = bars[cur_b - 1].oriented(side)
                if bb.c > ab.c > fill_o and good_signal(ab, 1) and good_signal(bb, 1):
                    fl = min(x.oriented(side).l for x in bars[init_b:cur_b])
                    ar_lvl = outside(fl, -1)
                    if ar_lvl > guarded:
                        guarded, stop_reason = ar_lvl, "actual_risk"
                    ar_done = True
            # Ch. 36 p.2789-2790: Premise Invalidation on two consecutive
            # strong opposite trend bars closing across continuous M5 EMA20.
            if cur_b >= init_b + 2:
                i1 = cur_b - 2 - init_b
                i2 = cur_b - 1 - init_b
                ab, bb = bars[cur_b - 2], bars[cur_b - 1]
                if (
                    good_signal(ab, -side)
                    and good_signal(bb, -side)
                    and side * (ab.c - fut_emas[i1]) < 0
                    and side * (bb.c - fut_emas[i2]) < 0
                ):
                    exit_m = k
                    exit_px = op
                    reason = stop_reason if op_o <= guarded else "premise_invalid"
                    break

        raw_path = (op, hi, lo, cl) if high_first else (op, lo, hi, cl)
        path_o = [side * p for p in raw_path]
        at_open = True
        if k == filled_m and op_o < trig_o:
            idx = next(j for j, x in enumerate(path_o) if x >= trig_o)
            path_o = path_o[idx:]
            at_open = False
        exited = False
        for j, x in enumerate(path_o):
            opening = at_open and j == 0
            if x <= guarded:
                exit_m = k
                exit_px = side * (op_o if opening else guarded)
                reason = stop_reason
                exited = True
                break
            if use_2r_cap and x >= target_o:
                exit_m = k
                exit_px = side * (op_o if opening else target_o)
                reason = "target_2r"
                exited = True
                break
        if exited:
            break
    return exit_m, exit_px, reason, (target_o if use_2r_cap else None)


def _simulate_day(
    bars: list[Bar],
    tape,
    times: list[str],
    state_in: CrossSessionState,
    variant: str,
    *,
    high_first: bool,
):
    """Single strictly chronological pass over a session, returning updated state."""
    st = state_in.copy()
    if st.h1_buf is None:
        st.h1_buf = []
    if st.recent_bars is None:
        st.recent_bars = []

    pb_side = 0
    pb_peak = 0
    pb_bottom = 0
    pb_legs = 0
    pb_bars = 0
    pb_falling = False
    pb_touched_ema = False
    pending: dict | None = None
    busy_until = -1
    trades: list[dict] = []
    journal: list[dict] = []
    sess_hi = bars[0].h
    sess_lo = bars[0].l

    for i, b in enumerate(bars):
        # Step A: execute pending stop order (from bar i-1) on bar i.
        if pending is not None and i > busy_until and not trades:
            side = pending["side"]
            trig_o = pending["trig_o"]
            stop_o = pending["stop_o"]
            sig_i = pending["sig_i"]
            status, filled_m, fill_o = _match_stop_order(
                tape, 5 * i, side, trig_o, stop_o, high_first=high_first
            )
            pending = None
            frac = size((side * trig_o) / SCALE, (side * stop_o) / SCALE)
            if status != "filled":
                journal.append(
                    dict(
                        side="long" if side == 1 else "short",
                        status=status,
                        signal_bar=times[5 * sig_i],
                        valid_from=times[5 * i],
                        trigger=(side * trig_o) / SCALE,
                        initial_stop=(side * stop_o) / SCALE,
                        target=None,
                        fraction=frac,
                        ambiguous=0,
                    )
                )
            else:
                exit_m, exit_px, reason, target_o = _manage_exit(
                    side,
                    filled_m,
                    fill_o,
                    trig_o,
                    stop_o,
                    bars,
                    tape,
                    st.ema5,
                    variant,
                    high_first=high_first,
                )
                entry_px = (side * fill_o) / SCALE
                exit_val = exit_px / SCALE
                gross = adverse_gross(entry_px, exit_val, side, 0)
                tick = adverse_gross(entry_px, exit_val, side, TICK_SIZE)
                rec = dict(
                    side="long" if side == 1 else "short",
                    status="filled",
                    signal_bar=times[5 * sig_i],
                    valid_from=times[5 * i],
                    entry_time=times[filled_m],
                    entry=entry_px,
                    exit_time=times[exit_m],
                    exit=exit_val,
                    reason=reason,
                    exit_model=variant.lower(),
                    trigger=(side * trig_o) / SCALE,
                    initial_stop=(side * stop_o) / SCALE,
                    target=(side * target_o) / SCALE if target_o is not None else None,
                    fraction=frac,
                    ambiguous=0,
                    gross=gross * frac,
                    net=net_of_commission(gross) * frac,
                    net_tick=net_of_commission(tick) * frac,
                )
                trades.append(rec)
                journal.append(rec)
                busy_until = exit_m // 5
        else:
            pending = None

        # Step B: bar i has closed -> update continuous M5 & 60m EMA20, swings, Always In.
        sess_hi = max(sess_hi, b.h)
        sess_lo = min(sess_lo, b.l)
        st.ema5 = float(b.c) if st.ema5 is None else st.ema5 + EMA_ALPHA * (b.c - st.ema5)
        st.h1_buf.append(b)
        if len(st.h1_buf) == H1_BARS:
            h1_c = float(st.h1_buf[-1].c)
            st.ema60 = h1_c if st.ema60 is None else st.ema60 + EMA_ALPHA * (h1_c - st.ema60)
            st.h1_buf = []
        st.recent_bars.append(b)
        if len(st.recent_bars) > 20:
            st.recent_bars = st.recent_bars[-20:]
        if len(st.recent_bars) >= 3:
            b0, b1, b2 = st.recent_bars[-3], st.recent_bars[-2], st.recent_bars[-1]
            if b1.h > b0.h and b1.h > b2.h:
                st.last_sth = b1.h
            if b1.l < b0.l and b1.l < b2.l:
                st.last_stl = b1.l

        if len(st.recent_bars) >= 2:
            pa, pb = st.recent_bars[-2], st.recent_bars[-1]
            if (
                good_signal(pa, 1)
                and good_signal(pb, 1)
                and pb.c > pa.c
                and pb.c > st.ema5
                and st.last_sth is not None
                and pb.c > st.last_sth
            ):
                if st.ai_bias != 1:
                    st.pb_origin = min(x.l for x in st.recent_bars[-6:])
                st.ai_bias = 1
                st.contrary_ema = 0
            elif (
                good_signal(pa, -1)
                and good_signal(pb, -1)
                and pb.c < pa.c
                and pb.c < st.ema5
                and st.last_stl is not None
                and pb.c < st.last_stl
            ):
                if st.ai_bias != -1:
                    st.pb_origin = -max(x.h for x in st.recent_bars[-6:])
                st.ai_bias = -1
                st.contrary_ema = 0
        if st.ai_bias != 0:
            if st.ai_bias * (b.c - st.ema5) < 0:
                st.contrary_ema += 1
                if st.contrary_ema >= 2:
                    st.ai_bias = 0
                    st.contrary_ema = 0
            else:
                st.contrary_ema = 0

        # Step C: advance H2 / L2 pullback state and screen signal bar i.
        if st.ai_bias == 0:
            pb_side = 0
        elif pb_side != st.ai_bias:
            pb_side = st.ai_bias
            ob = b.oriented(pb_side)
            pb_peak, pb_bottom = ob.h, ob.l
            pb_legs = 0
            pb_bars = 0
            pb_falling = False
            pb_touched_ema = ob.l <= pb_side * st.ema5
        elif i >= 1:
            side = pb_side
            prev_o = bars[i - 1].oriented(side)
            cur_o = b.oriented(side)
            if cur_o.h > pb_peak:
                # Ch. 9 p.574: new trend extreme resets pullback count.
                pb_peak, pb_bottom = cur_o.h, cur_o.l
                pb_legs = 0
                pb_bars = 0
                pb_falling = False
                pb_touched_ema = cur_o.l <= side * st.ema5
            else:
                if pb_legs > 0 or cur_o.l < prev_o.l:
                    pb_bars += 1
                    if cur_o.l <= side * st.ema5:
                        pb_touched_ema = True
                if cur_o.l < prev_o.l:
                    if not pb_falling:
                        pb_legs += 1
                        pb_falling = True
                    pb_bottom = min(pb_bottom, cur_o.l)
                elif cur_o.h > prev_o.h:
                    pb_falling = False

                h1_ok = st.ema60 is not None and side * (b.c - st.ema60) > 0
                mid_leg = (st.pb_origin + pb_peak) / 2
                ret50_ok = pb_bottom <= mid_leg
                o_shi = max(side * sess_hi, side * sess_lo)
                o_slo = min(side * sess_hi, side * sess_lo)
                top3_ok = 3 * (o_shi - cur_o.h) >= (o_shi - o_slo)

                if (
                    i < len(bars) - 1
                    and i >= busy_until
                    and not trades
                    and pb_legs == 2
                    and pb_falling
                    and pb_bars < MAX_PULLBACK_BARS
                    and good_signal(b, side)
                    and side * (b.c - st.ema5) > 0
                    and h1_ok
                    and pb_touched_ema
                    and ret50_ok
                    and top3_ok
                ):
                    trig_o = oriented_trigger(cur_o.h, side)
                    stop_o = outside(pb_bottom, -1)
                    risk_o = trig_o - stop_o
                    # Ch. 19 p.1614-1617 & Ch. 31 p.2425-2426: >= 2R room to
                    # opposing obstacle and >= 0.5% minimum swing move.
                    obs_levels = [o_shi]
                    if st.pdh is not None and st.pdl is not None:
                        obs_levels.append(side * (st.pdh if side == 1 else st.pdl))
                    ahead = [lvl for lvl in obs_levels if lvl > cur_o.c]
                    nearest_obs = min(ahead) if ahead else None
                    obs_ok = nearest_obs is None or (
                        (nearest_obs - trig_o) >= MIN_ROOM_R * risk_o
                    )
                    swing_ok = (MIN_ROOM_R * risk_o) >= MIN_SWING_PCT * abs(trig_o)
                    if risk_o > 0 and obs_ok and swing_ok:
                        pending = dict(
                            side=side, trig_o=trig_o, stop_o=stop_o, sig_i=i
                        )
                        pb_legs = 3

    st.pdh = sess_hi
    st.pdl = sess_lo
    return trades, journal, st


def run_day(rows, state_in: CrossSessionState, variant: str = VERSION):
    bars, tape = aggregate(rows)
    times = rows.time.tolist()
    trades, journal, next_state = _simulate_day(
        bars, tape, times, state_in, variant, high_first=True
    )
    alt_trades, _, _ = _simulate_day(
        bars, tape, times, state_in, variant, high_first=False
    )
    if trades or alt_trades:
        sig_p = [
            (t["entry_time"], t["exit_time"], round(t["exit"], 6), t["reason"])
            for t in trades
        ]
        sig_a = [
            (t["entry_time"], t["exit_time"], round(t["exit"], 6), t["reason"])
            for t in alt_trades
        ]
        if sig_p != sig_a:
            for t in trades:
                t["ambiguous"] = 1
    return trades, alt_trades, journal, next_state


def run_panel(panel: str, cache: Path, out: Path, variants=VARIANTS):
    unknown = set(variants) - set(VARIANTS)
    if unknown:
        raise ValueError(f"Unknown variants: {sorted(unknown)}")
    out = Path(out)
    out.mkdir(exist_ok=True, parents=True)
    frames, calendar, manifest = load_panel(panel, cache)
    frames = list(frames)
    all_trades, all_summary, all_curves = [], [], []
    for variant in variants:
        trades, days, omitted, journal = [], [], [], []
        for symbol, frame in frames:
            state = CrossSessionState()
            valid = 0
            for day, rows, reason, reset in session_rows(frame, calendar):
                if reset:
                    state = CrossSessionState()
                if reason:
                    state = CrossSessionState()
                    omitted.append([symbol, day, reason])
                    continue
                rows = rows.assign(time=rows.index.strftime("%H:%M"))
                valid += 1
                day_trades, alt_trades, day_journal, state = run_day(
                    rows, state, variant
                )
                for r in day_trades:
                    trades.append(dict(r, version=variant, symbol=symbol, date=day))
                for r in day_journal:
                    journal.append(dict(r, symbol=symbol, date=day))
                days.append(
                    dict(
                        version=variant,
                        symbol=symbol,
                        date=day,
                        trades=len(day_trades),
                        gross=sum(t["gross"] for t in day_trades),
                        net=sum(t["net"] for t in day_trades),
                        one_tick=sum(t["net_tick"] for t in day_trades),
                        low_first=sum(t["net"] for t in alt_trades),
                        ambiguous=sum(t["ambiguous"] for t in day_trades),
                    )
                )
            if not valid or (panel != "extra" and valid < 0.9 * len(calendar)):
                raise ValueError(f"{symbol} coverage below 90% on {panel}")
        trades_df = as_table(trades, TRADE_FIELDS)
        daily_df = pd.DataFrame(days)
        summary, curves = summarize(trades_df, daily_df, calendar, (variant,))
        all_trades.append(trades_df)
        all_summary.append(summary)
        all_curves.append(curves)
        orders_df = as_table(journal, ORDER_FIELDS)
        if variant == VERSION:
            yearly = (1 + curves[["gross", "net", "one_tick"]]).groupby(
                [curves.version, curves.symbol, curves.date.str[:4].rename("year")]
            ).prod() - 1
            for name, table in [
                ("trades", trades_df),
                ("daily", daily_df),
                ("orders", orders_df),
                ("summary", summary),
                ("curves", curves),
                ("yearly", yearly.reset_index()),
            ]:
                table.to_csv(out / f"{panel}_{name}.csv", index=False)
    combined_summary = pd.concat(all_summary, ignore_index=True)
    combined_trades = pd.concat(all_trades, ignore_index=True)
    combined_curves = pd.concat(all_curves, ignore_index=True)
    combined_summary.to_csv(out / f"{panel}_variants_summary.csv", index=False)
    combined_trades.to_csv(out / f"{panel}_variants_trades.csv", index=False)
    combined_curves.to_csv(out / f"{panel}_variants_curves.csv", index=False)
    (out / f"{panel}_sha256.json").write_text(
        json.dumps(manifest, indent=2, sort_keys=True)
    )
    return combined_summary, combined_trades


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--panel",
        choices=[*PANEL_ORDER, "extra", "all"],
        default="history",
    )
    parser.add_argument("--cache", type=Path, default=Path("results/fft-cache"))
    parser.add_argument("--out", type=Path)
    parser.add_argument("--variants", default=",".join(VARIANTS))
    args = parser.parse_args()
    panels = PANEL_ORDER if args.panel == "all" else (args.panel,)
    variants = tuple(v.strip() for v in args.variants.split(",") if v.strip())
    for panel in panels:
        out = args.out or Path("results") / "fft-brooks-lib"
        summary, _ = run_panel(panel, args.cache, out, variants)
        for variant in variants:
            line = summary[
                (summary.symbol == "portfolio") & (summary.version == variant)
            ]
            print(
                panel,
                variant,
                line[["trades", "wins", "net", "drawdown", "one_tick"]]
                .to_string(index=False, float_format=lambda n: f"{n:.3%}"),
            )


if __name__ == "__main__":
    main()
