"""Smoke check for the adapter. Expects the locked engine totals. Does not modify the engine."""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import service


def fail(message: str) -> None:
    raise SystemExit(message)


def main() -> None:
    workspace = service.workspace()
    official = {book["id"]: book for book in workspace["official"]}
    none = official["official-none"]
    handover = official["official-handover"]
    if none["summary"]["trades"] != 56 or len(none["trades"]) != 56 or none["summary"]["net_pct_2dp"] != 0.03:
        fail(f"official none {none['summary']}")
    if none["summary"]["wins"] != 27 or none["replay_matches_file"] is not True:
        fail("official none replay")
    if handover["summary"]["trades"] != 38 or len(handover["trades"]) != 38 or handover["summary"]["net_pct_2dp"] != 0.37:
        fail(f"official handover {handover['summary']}")
    if handover["replay_matches_file"] is not True or handover["official"] is not True:
        fail("official handover flags")

    diagnostic = workspace["diagnostic"]
    if diagnostic["official"] is not False or diagnostic["trade_count"] != 55:
        fail("diagnostic flags")
    grid = {row["cost_pct"]: row for row in diagnostic["fee_grid_stop"]}
    expected = {0.03: 3.19, 0.05: 0.99, 0.10: -4.51}
    for cost, net in expected.items():
        row = grid[cost]
        if row["net_pct_2dp"] != net or row["trades"] != 55:
            fail(f"fee grid {row}")
        if row["engine_grid_pct"] != row["net_pct"]:
            fail(f"commission_grid diverged {row}")
    wins = [diagnostic["fills"]["stop"]["by_cost"][key]["wins"] for key in ("0.0003", "0.0005", "0.0010")]
    if wins != [29, 27, 24]:
        fail(f"fee win counts changed unexpectedly {wins}")
    close = diagnostic["fills"]["close"]["by_cost"]["0.0003"]
    if close["net_pct"] != 3.3243 or close["trades"] != 55:
        fail(f"close fill {close}")
    if diagnostic["exit_price_differs"] != 38:
        fail(f"exit differs {diagnostic['exit_price_differs']}")

    caps = workspace["caps"]
    if caps["cleaned_volume_differs"] != 321 or caps["full_day_matches_stored_volume"] is not True:
        fail(f"caps {caps}")
    if caps["official_morning_signals"] != 39 or caps["raw_above_full_day"] != 336:
        fail(f"cap counts {caps}")
    if caps["official"] is not False:
        fail("caps labeled official")

    if workspace["sample"]["buy_hold_2dp"] != -27.51 or workspace["sample"]["buy_hold_definition"] != "engine.evaluate.buy_and_hold":
        fail(f"buy hold {workspace['sample']}")
    if workspace["constants"]["borrow_annual"] != 0:
        fail("borrow")

    bars = service.bars_payload()
    if len(bars) != 7231:
        fail(f"bars {len(bars)}")
    first = diagnostic["trades"][0]
    candle = bars[first["entry_idx"]]
    if abs(candle[2] - first["entry"]) > 0.001:
        fail(f"entry index mismatch {candle} {first['entry']}")

    archive = {book["id"]: book for book in workspace["archive"]}
    if "vbt" in archive or any("vbt" in book["file"].lower() for book in archive.values()):
        fail("prefilter file was loaded")
    aaoi = service.archive_detail("aaoi-v2")
    if aaoi["net_pct_2dp"] != -5.90 or aaoi["unreproducible"] is not True or aaoi["bars"] is not None:
        fail(f"aaoi v2 {aaoi['net_pct']} bars={aaoi['bars'] is not None}")
    if aaoi["kline_entry_misses"] != 2:
        fail(f"aaoi alignment {aaoi['kline_entry_matches']} {aaoi['kline_entry_misses']}")
    if aaoi["engine_replay_trades"] != 24 or aaoi["engine_replay_net_pct"] != -2.733:
        fail(f"aaoi replay {aaoi.get('engine_replay_net_pct')} {aaoi.get('engine_replay_trades')}")
    variants = {book["id"]: book for book in workspace["cap_variants"]}
    if variants["fullday"]["official"] or variants["fullday"]["trades"] != 56 or variants["fullday"]["net_pct_2dp"] != 0.03:
        fail(f"fullday cap {variants['fullday']}")
    if variants["expanding"]["trades"] != 55 or variants["expanding"]["net_pct_2dp"] != 2.25:
        fail(f"expanding cap {variants['expanding']}")
    if variants["prior_day"]["official"] or variants["prior_day"]["net_pct_2dp"] != 0.05:
        fail(f"prior-day cap {variants['prior_day']}")
    if variants["uncapped"]["net_pct_2dp"] != -1.26:
        fail(f"uncapped {variants['uncapped']}")
    cold = service.run_payload("none", False)
    if cold["official"] or cold["enforce_warmup"] or cold["trade_count"] != 55:
        fail(f"warmup off {cold['trade_count']} {cold['enforce_warmup']}")
    if cold["fee_grid_stop"][0]["net_pct_2dp"] != 3.19:
        fail("warmup off moved the locked diagnostic sum")

    nvda_v1 = service.archive_detail("nvda-v1")
    if nvda_v1["net_pct_2dp"] != -8.30 or nvda_v1["trade_count"] != 127:
        fail(f"nvda v1 {nvda_v1['summary'] if 'summary' in nvda_v1 else nvda_v1['net_pct_2dp']}")
    if nvda_v1["kline_entry_misses"] != 0:
        fail("nvda v1 entries")

    session = service.run_payload("session")
    handover_run = service.run_payload("handover")
    if session["official"] or handover_run["official"]:
        fail("corrected calendars labeled official")
    session_days = {row["date"] for row in session["trades"]}
    handover_days = {row["date"] for row in handover_run["trades"]}
    if "2026-11-17" not in session_days or "2026-11-17" in handover_days:
        fail("blackout calendars")
    if len(session["trades"]) != session["trade_count"]:
        fail("session count")

    try:
        service.run_payload("custom")
        fail("custom blackout was accepted")
    except ValueError:
        pass
    try:
        service.export_csv({"kind": "archive", "id": "nvda-vbt"})
        fail("vbt export was accepted")
    except ValueError:
        pass

    filename, csv_text = service.export_csv({"kind": "corrected", "blackout": "none", "layout": "engine"})
    header = csv_text.splitlines()[0]
    if "net_stop" not in header or "gross_close" not in header:
        fail(header)
    if not filename.startswith("NOT-OFFICIAL"):
        fail(filename)
    official_name, _official_csv = service.export_csv({"kind": "official", "blackout": "none"})
    if not official_name.startswith("OFFICIAL"):
        fail(official_name)

    blob = json.dumps(
        {
            "gaps": workspace["gaps"],
            "fees": diagnostic["fee_grid_stop"],
            "archive": workspace["archive"],
            "caps": caps,
        },
        ensure_ascii=False,
    )
    if "3.91" in blob or "+3.91" in blob:
        fail("prefilter figure leaked into adapter labels")

    print("adapter check ok")
    print(
        f"official {none['summary']['trades']} @ {none['summary']['net_pct_2dp']} "
        f"and {handover['summary']['trades']} @ {handover['summary']['net_pct_2dp']}"
    )
    print(
        "diagnostic fees",
        [(row["cost_pct"], row["net_pct_2dp"], row["trades"]) for row in diagnostic["fee_grid_stop"]],
    )
    print("close fill", close["net_pct"], "cap differs", caps["cleaned_volume_differs"])
    print("aaoi v2", aaoi["net_pct"], "entry misses", aaoi["kline_entry_misses"])


if __name__ == "__main__":
    main()
