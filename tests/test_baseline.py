"""Lock the bundled CSV totals. These files are the historical record."""

import pandas as pd

from engine.constants import ORIGINAL_BLACKOUT
from engine.data import (
    BARS_V3,
    ROOT,
    TRADES_BLACKOUT,
    TRADES_NO_BLACKOUT,
    TRADES_VBT_PREFILTER,
    load_trades,
    sha256,
    trade_summary,
)
from engine.legacy import run_close_stops

# sha256 of the files imported in v0 (a2727c66). A silent rewrite fails here.
HASHES = {
    "NVDA_v3_clean_noblackout_trades.csv": "f5b87d1860928bb64f8c52caa9a84295d6b455d5d41fd5f1800506af99be485e",
    "NVDA_v3_clean_blackout_trades.csv": "d6058541cd6ba4966f8d5f61fa528a864b0291d45b080438caeb548d41248d9c",
    "NVDA_v3_clean_bars.csv": "7bed2ec2fc4ab4dcf9b8d2f1f288a10b663f0b163fd24a1a71d1c8e8dc42a306",
    "nvda_1m_trades.csv": "51d96caa9f46ddff5bd14a7643e211ea5cd8e3f569aeb23477071b43581f57bc",
    "AAOI_1m_trades.csv": "1b2058641406fd127d0919368626b557bbbe9b0bf9895eb9bb265cce03cb1edb",
    "nvda_1m_08_trades.csv": "d72040e9bb2b013c522d58e3f39d0da6d75568d8533320395800a7e7142b4632",
    "NVDA_v2_trades.csv": "fd3032909b7ee64345e32db5898d3be5881503d3eeeae6b2e27f7cc4387c0910",
    "AAOI_v2_trades.csv": "ee7ed6b79d9c54ba8bb4af3e3637b9a5314091219bfcbb00bbf42395640fec0b",
    "NVDA_vbt_trades.csv": "4e6cb09e1a8d58103014cf1aa58cb7c86ac4d54fd8aa59b8f5347e855f74bee8",
    "NVDA_v2_expanded_trades.csv": "9d9c4c488a5928c304b287e3a4bf37ae0745c241290dd66b5a08e17465fff301",
    "NVDA_v3_news_trades.csv": "d66dde0db2cfc8257108cbe19bdc613fda35250298ad136b2f6fa8e80f79235a",
}


def test_bundled_csv_hashes():
    for name, digest in HASHES.items():
        assert sha256(ROOT / name) == digest


def test_handover_totals_round_to_the_published_percents():
    expect = {
        "nvda_1m_trades.csv": (127, -8.30, 44.9),
        "AAOI_1m_trades.csv": (141, -40.24, 35.5),
        "nvda_1m_08_trades.csv": (61, -4.75, 44.3),
        "NVDA_v2_trades.csv": (24, 0.17, 50.0),
        "AAOI_v2_trades.csv": (24, -5.90, 33.3),
        TRADES_NO_BLACKOUT: (56, 0.03, 48.2),
        TRADES_BLACKOUT: (38, 0.37, 50.0),
    }
    for name, (n, total, win) in expect.items():
        summary = trade_summary(load_trades(name))
        assert summary["trades"] == n
        assert round(summary["total_net_pct"], 2) == total
        assert round(100 * summary["win_rate"], 1) == win


def test_legacy_replay_matches_both_v3_files():
    bars = pd.read_csv(ROOT / BARS_V3)
    bars["date"] = bars["date"].astype(str)
    plain = run_close_stops(bars)
    blocked = run_close_stops(bars, set(ORIGINAL_BLACKOUT))
    for got, name in ((plain, TRADES_NO_BLACKOUT), (blocked, TRADES_BLACKOUT)):
        ref = load_trades(name)
        assert list(got["signal_time"]) == list(ref["signal_time"])
        assert list(got["side"]) == list(ref["side"])
        assert list(got["reason"]) == list(ref["reason"])
        assert list(got["net_pct"]) == list(ref["net_pct"])


def test_prefilter_file_is_not_the_56_trade_baseline():
    raw = pd.read_csv(ROOT / TRADES_VBT_PREFILTER)
    assert len(raw) == 32
    assert round(100 * raw["Return"].sum(), 2) == 3.92
    # 3.91% in the handover is this file rounded one digit further. It is a different rule.
    assert abs(100 * raw["Return"].sum() - 3.91) < 0.02
