"""Truncation, warmup, snapshots, regimes, the NYSE calendar, stress, breakers.

The locked baseline stays the bundled v3 close-stop book. Nothing here treats
a diagnostic tier as that baseline, and no circuit-breaker threshold is taken
from the NVDA sample.
"""

import pandas as pd
import pytest

from engine.backtest import add_features, entry_signal, raw_signals, run
from engine.breaker import CircuitBreaker, resolve_breaker
from engine.calendar import PINNED_EXCHANGE_CALENDARS, is_session, session_close_hhmm
from engine.constants import COST_GRID, LOOKAHEAD_ATOL, STRESS_SPREADS, STRESS_TICKS, TICK_SIZE
from engine.data import ROOT, load_bars
from engine.evaluate import buy_and_hold, describe_performance, trade_uncertainty
from engine.lookahead import (
    PRICE_COLUMNS,
    VOLUME_COLUMNS,
    assert_no_lookahead,
    grid_positions,
    lookahead_report,
    signal_array,
    violations,
)
from engine.session import session_ends, signal_end_for_day
from engine.snapshot import SNAPSHOT_COLUMNS, assert_snapshot_identity
from engine.stress import ROLE, adverse_gross, stress_table
from engine.warmup import startup_comparison, warmup_start_index


def _stamp(df: pd.DataFrame, digest: str = "synthetic") -> pd.DataFrame:
    out = df.copy()
    out["feed"] = "yahoo"
    out["snapshot_sha256"] = digest
    out["snapshot_source"] = "yahoo"
    out["snapshot_timestamp"] = "2026-11-02 20:00:00+00:00"
    return out


def _rising_day(n=40, volumes=None, crash_low=False, day="2026-11-02", start="10:00") -> pd.DataFrame:
    hour, minute = (int(part) for part in start.split(":"))
    base = hour * 60 + minute
    volumes = volumes or {}
    rows = []
    for i in range(n):
        clock = base + i
        hh, mm = divmod(clock, 60)
        open_ = 100.0 + i * 0.10
        close = open_ + 0.10
        high = close + 0.02
        low = open_ * 0.994 if crash_low else open_ - 0.02
        vol = float(volumes.get(i, 1000.0))
        rows.append(
            {
                "open": open_,
                "high": max(high, open_, close),
                "low": min(low, open_, close),
                "close": close,
                "volume": vol,
                "vol_raw": vol,
                "date": day,
                "time": f"{hh:02d}:{mm:02d}",
                "ts": f"{day} {hh:02d}:{mm:02d}:00+00:00",
            }
        )
    return _stamp(pd.DataFrame(rows))


def _zero_row(**overrides):
    row = {
        "cut": 0,
        "rows_compared": 1,
        "spike_cutoff": False,
        "interior_signal_mismatches": 0,
        "last_signal_mismatch": 0,
    }
    for name in PRICE_COLUMNS + VOLUME_COLUMNS:
        row[f"interior_{name}"] = 0.0
        row[f"last_{name}"] = 0.0
    row.update(overrides)
    return row


def test_readme_keeps_locked_wording():
    english = (ROOT / "README.md").read_text()
    chinese = (ROOT / "README.zh.md").read_text()
    for body in (english, chinese):
        assert "QUANT_NEW_ENGINE_DIR" in body
        assert "5.901%" in body
        assert "2.733%" in body
        assert "+0.05%" in body
        assert "+2.25%" in body
        assert "<kbd>" not in body
    assert "assets/readme/en-on.svg" in english
    assert "assets/readme/zh-off.svg" in english
    assert "assets/readme/en-off.svg" in chinese
    assert "assets/readme/zh-on.svg" in chinese
    assert "root directory" in english
    assert "package folder" in english
    assert "根目录" in chinese
    assert "engine` 包目录" in chinese


def test_even_a_spike_cutoff_requires_zero_residuals():
    assert LOOKAHEAD_ATOL == 0.0
    spike_error = pd.DataFrame([_zero_row(spike_cutoff=True, last_atr=1.0, last_signal_mismatch=1)])
    assert not violations(spike_error).empty
    assert not violations(pd.DataFrame([_zero_row(spike_cutoff=False, last_atr=1.0)])).empty
    assert not violations(pd.DataFrame([_zero_row(spike_cutoff=True, last_vol_sma20=1.0)])).empty
    assert not violations(pd.DataFrame([_zero_row(spike_cutoff=True, interior_vwap=1.0)])).empty


def test_checker_rejects_a_forward_shift(monkeypatch):
    frame = _rising_day(36)

    def shifted(df, **kwargs):
        from engine.backtest import add_features

        out = add_features(df, **kwargs)
        out["atr"] = out["atr"].shift(-1)
        return out

    monkeypatch.setattr("engine.lookahead.add_features", shifted)
    report = lookahead_report(frame, list(range(len(frame))))
    with pytest.raises(AssertionError, match="lookahead residual"):
        assert_no_lookahead(report)


def test_vectorized_signal_matches_the_row_predicate():
    bars = load_bars()
    frame = add_features(bars)
    ends = session_ends(frame["date"], frame["time"])
    got = signal_array(frame, ends)
    from engine.backtest import _signal_codes

    fast_codes = _signal_codes(frame, ends)
    assert (fast_codes == got).all()
    positions = set(range(0, len(frame), 17)).union(range(40))
    spike = frame.index[(frame["date"] == "2026-11-10") & (frame["time"] == "13:00")][0]
    positions.update(range(int(spike) - 2, int(spike) + 3))
    for i in sorted(positions):
        row = frame.iloc[i]
        assert got[i] == entry_signal(row, ends[str(row["date"])], position=i)

    # Partial session-end maps must still default missing dates to 00:00.
    partial_ends = {"2026-11-02": "15:30"}
    partial_arr = signal_array(frame, partial_ends)
    partial_codes = _signal_codes(frame, partial_ends)
    assert (partial_arr == partial_codes).all()
    non_first_day = frame["date"].astype(str).to_numpy() != "2026-11-02"
    assert (partial_arr[non_first_day] == 0).all()


def test_truncated_indicators_match_on_a_short_frame_and_on_the_sample():
    short = _rising_day(48)
    assert_no_lookahead(lookahead_report(short, list(range(len(short)))))
    bars = load_bars()
    # Every 10 minutes, every bar of the spike session, and the startup prefix.
    positions = grid_positions(bars, stride=10, full_dates=("2026-11-10",))
    positions = sorted(set(positions).union(range(80)))
    report = lookahead_report(bars, positions)
    assert_no_lookahead(report)
    spike = bars.index[(bars["date"] == "2026-11-10") & (bars["time"] == "13:00")][0]
    spike_rows = report[report["cut"] == spike]
    assert len(spike_rows) == 1
    assert (spike_rows.filter(regex="^last_") == 0).all().all()


def test_warmup_guard_blocks_the_startup_window_and_leaves_this_sample_unchanged():
    assert warmup_start_index() == 19
    early = _rising_day(40, volumes={15: 20000.0})
    table = startup_comparison(early)
    assert table.loc[0, "signals_with_guard"] == 0
    assert table.loc[0, "trades_with_guard"] == 0
    assert table.loc[0, "signals_without_guard"] >= 1
    assert table.loc[0, "trades_without_guard"] >= 1
    assert table.loc[0, "role"].startswith("startup-window comparison")
    guarded = raw_signals(early, enforce_warmup=True)
    assert all(position >= 19 for position, _side in guarded)

    bars = load_bars()
    sample = startup_comparison(bars)
    assert sample.loc[0, "signals_with_guard"] == 0
    assert sample.loc[0, "trades_with_guard"] == 0
    with_guard = run(bars)
    without = run(bars, enforce_warmup=False)
    assert list(with_guard["signal_time"]) == list(without["signal_time"])
    assert (with_guard["signal_idx"] >= warmup_start_index()).all()
    assert len(with_guard) == 55
    assert round(100 * with_guard["net_stop"].sum(), 4) == 3.1828


def test_mixed_snapshots_and_mixed_tapes_fail_closed():
    clean = load_bars()
    other = load_bars("NVDA_v2_expanded_bars.csv")
    assert clean["snapshot_sha256"].nunique() == 1
    assert clean["snapshot_sha256"].iloc[0] != other["snapshot_sha256"].iloc[0]
    mixed = pd.concat([clean.head(30), other.head(30)], ignore_index=True)
    with pytest.raises(ValueError, match="mixed snapshots"):
        run(mixed)

    retimed = clean.head(20).copy()
    retimed.loc[retimed.index[10:], "snapshot_timestamp"] = "1999-01-01 00:00:00+00:00"
    with pytest.raises(ValueError, match="mixed snapshots"):
        run(retimed)

    crossed = clean.head(20).copy()
    crossed.loc[crossed.index[10:], "feed"] = "iex"
    with pytest.raises(ValueError, match="mixed feeds"):
        run(crossed)

    inconsistent = clean.head(5).copy()
    inconsistent["feed"] = "iex"
    with pytest.raises(ValueError, match="Yahoo"):
        assert_snapshot_identity(inconsistent)

    iex_only = clean.head(5).copy()
    iex_only["feed"] = "iex"
    iex_only["snapshot_source"] = "iex"
    assert_snapshot_identity(iex_only)

    unlocked = clean.head(5).drop(columns=list(SNAPSHOT_COLUMNS))
    with pytest.raises(ValueError, match="snapshot identity"):
        run(unlocked)


def test_regime_report_is_more_than_one_total():
    bars = load_bars()
    trades = run(bars)
    perf = describe_performance(bars, trades)
    assert perf["buy_and_hold"] == pytest.approx(buy_and_hold(bars))
    assert set(perf["by_regime"]["regime"]) == {"up", "down", "range"}
    assert set(perf["by_side"]["side"]) == {"long", "short"}
    assert (perf["by_regime"].set_index("regime").loc[["up", "down"], "sessions"] > 0).all()
    assert (perf["by_side"]["trades"] > 0).all()
    stats = trade_uncertainty(trades["net_stop"])
    assert perf["overall"]["trades"] == len(trades)
    assert perf["overall"]["expectancy"] == pytest.approx(stats["expectancy"])
    assert perf["overall"]["se"] == pytest.approx(stats["se"])
    assert "not a baseline" in perf["difference_note"]
    assert "excess return" in perf["difference_note"]
    assert "baseline" not in perf["by_regime"].columns


def test_pinned_nyse_calendar_drives_early_closes_and_ignores_truncation():
    import exchange_calendars as xcals

    assert xcals.__version__ == PINNED_EXCHANGE_CALENDARS == "4.13.1"
    assert session_close_hhmm("2026-11-27") == "13:00"
    assert signal_end_for_day("2026-11-27") == "12:30"
    assert not is_session("2026-11-26")
    assert signal_end_for_day("2026-11-26") is None
    assert session_close_hhmm("2026-12-24") == "13:00"
    assert signal_end_for_day("2026-12-24") == "12:30"
    assert not is_session("2026-12-25")
    assert session_close_hhmm("2026-11-25") == "16:00"
    assert signal_end_for_day("2026-11-25") == "15:30"

    bars = load_bars()
    ends = session_ends(bars["date"], bars["time"])
    assert ends["2026-11-27"] == "12:30"
    assert all(value == "15:30" for day, value in ends.items() if day != "2026-11-27")
    # A frame that stops at 11:00 must not be treated as an early close.
    morning = bars[bars["time"] <= "11:00"]
    morning_ends = session_ends(morning["date"], morning["time"])
    assert morning_ends["2026-11-25"] == "15:30"
    assert morning_ends["2026-11-27"] == "12:30"
    # A fake late bar on the early-close day still uses the calendar.
    assert session_ends(["2026-11-27"], ["15:59"])["2026-11-27"] == "12:30"
    assert session_ends(["2026-11-26"], ["15:59"])["2026-11-26"] == "00:00"
    trades = run(bars)
    late = trades[(trades["date"] == "2026-11-27") & (trades["signal_time"] > "12:30")]
    assert late.empty


def test_slippage_tiers_are_predeclared_stress_and_not_a_baseline():
    assert STRESS_TICKS == (0, 1, 2)
    assert STRESS_SPREADS == (0.01, 0.05)
    assert TICK_SIZE == 0.01
    long_gross = adverse_gross(100.0, 101.0, 1, 0.01)
    assert long_gross == pytest.approx(100.99 / 100.01 - 1.0)
    assert adverse_gross(100.0, 101.0, 1, 0.0) == pytest.approx(0.01)
    short_gross = adverse_gross(100.0, 99.0, -1, 0.01)
    assert short_gross == pytest.approx(-1.0 * (99.01 / 99.99 - 1.0))
    # Half of a $0.01 spread is $0.005 on each fill, which is not one full tick.
    assert adverse_gross(100.0, 101.0, 1, 0.005) > long_gross

    bars = load_bars()
    trades = run(bars)
    table = stress_table(trades)
    assert set(table["role"]) == {ROLE}
    assert ROLE == "stress diagnostic, not a baseline"
    assert list(table["tier"].drop_duplicates()) == [
        "0 ticks",
        "1 tick adverse",
        "2 ticks adverse",
        "spread $0.01",
        "spread $0.05",
    ]
    assert set(table["commission_per_side"]) == set(COST_GRID)
    assert set(table["fill"]) == {"stop", "close"}
    zero = table[(table["fill"] == "stop") & (table["tier"] == "0 ticks") & (table["commission_per_side"] == 0.0003)]
    assert zero["sum_net"].iloc[0] == pytest.approx(trades["net_stop"].sum())
    stop = table[table["fill"] == "stop"]
    for rate in COST_GRID:
        part = stop[stop["commission_per_side"] == rate].set_index("tier")["sum_net"]
        assert part["2 ticks adverse"] <= part["1 tick adverse"] <= part["0 ticks"]
        assert part["spread $0.05"] <= part["spread $0.01"] <= part["0 ticks"]


def test_circuit_breakers_default_off_and_an_explicit_threshold_works():
    default = CircuitBreaker()
    assert default.daily_loss_enabled is False
    assert default.consecutive_stop_enabled is False
    assert default.daily_loss_limit is None
    assert default.consecutive_stop_limit is None
    with pytest.raises(ValueError, match="unset"):
        resolve_breaker(CircuitBreaker(daily_loss_enabled=True))
    with pytest.raises(ValueError, match="unset"):
        resolve_breaker(CircuitBreaker(consecutive_stop_enabled=True))

    # The limits below are fixture values for this constructed day. They are
    # not estimated from the bundled NVDA or AAOI sample.
    day = _rising_day(40, volumes={20: 20000.0, 23: 20000.0, 26: 20000.0}, crash_low=True)
    plain = run(day)
    assert len(plain) == 3
    assert list(plain["reason_stop"]) == ["stop", "stop", "stop"]
    armed_but_off = CircuitBreaker(daily_loss_limit=0.001, consecutive_stop_limit=2)
    assert len(run(day, breaker=armed_but_off)) == 3
    stopped = run(day, breaker=CircuitBreaker(consecutive_stop_enabled=True, consecutive_stop_limit=2))
    assert len(stopped) == 2
    halted = run(day, breaker=CircuitBreaker(daily_loss_enabled=True, daily_loss_limit=0.001))
    assert len(halted) == 1

    bars = load_bars()
    base = run(bars)
    assert list(run(bars, breaker=CircuitBreaker())["signal_time"]) == list(base["signal_time"])
    assert list(run(bars, breaker=armed_but_off)["signal_time"]) == list(base["signal_time"])


def test_breaker_and_stress_reject_invalid_bounds_and_types():
    for bad_breaker in (
        CircuitBreaker(daily_loss_enabled=True, daily_loss_limit=float("nan")),
        CircuitBreaker(daily_loss_enabled=True, daily_loss_limit=float("inf")),
        CircuitBreaker(daily_loss_enabled=True, daily_loss_limit=True),
        CircuitBreaker(daily_loss_enabled=True, daily_loss_limit=0.0),
        CircuitBreaker(consecutive_stop_enabled=True, consecutive_stop_limit=True),
        CircuitBreaker(consecutive_stop_enabled=True, consecutive_stop_limit=1.5),
        CircuitBreaker(consecutive_stop_enabled=True, consecutive_stop_limit=0),
        CircuitBreaker(daily_loss_enabled=1, daily_loss_limit=0.01),
    ):
        with pytest.raises(ValueError):
            resolve_breaker(bad_breaker)

    for bad_call in (
        lambda: adverse_gross(100.0, 101.0, 1, -0.01),
        lambda: adverse_gross(100.0, 101.0, 1, float("nan")),
        lambda: adverse_gross(100.0, 101.0, 1, True),
        lambda: adverse_gross(100.0, 101.0, 0, 0.01),
        lambda: adverse_gross(100.0, 101.0, True, 0.01),
        lambda: adverse_gross(0.0, 101.0, 1, 0.01),
        lambda: stress_table(pd.DataFrame(), rates=(-0.001,)),
    ):
        with pytest.raises(ValueError):
            bad_call()
