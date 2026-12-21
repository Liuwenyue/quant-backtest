"""Smoke check for the adapter. Expects the locked engine totals. Does not modify the engine."""

from __future__ import annotations

import json
import threading
import sys
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import app
import service
from engine.constants import CAP_MULTIPLE, HOLD_BARS, STOP, TARGET, THRESH_FLOOR
from engine.params import CAP_EXPANDING, CAP_MODES, CAP_SAME_SESSION


def fail(message: str) -> None:
    raise SystemExit(message)


def _http_request(port: int, method: str, path: str, body: bytes | None = None, headers: dict | None = None):
    conn = HTTPConnection("127.0.0.1", port, timeout=10)
    try:
        req_headers = dict(headers or {})
        if body is not None and "Content-Type" not in req_headers:
            req_headers["Content-Type"] = "application/json"
        conn.request(method, path, body=body, headers=req_headers)
        response = conn.getresponse()
        raw = response.read()
        return response.status, dict(response.getheaders()), raw
    finally:
        conn.close()


def check_http() -> None:
    class QuietHandler(app.Handler):
        def log_message(self, fmt: str, *args) -> None:
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), QuietHandler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        status, headers, raw = _http_request(port, "GET", "/api/health")
        if status != 200 or json.loads(raw) != {"ok": True, "yahoo": False, "orders": False}:
            fail(f"health {status} {raw}")
        if headers.get("X-Content-Type-Options") != "nosniff":
            fail(f"missing nosniff header {headers}")

        status, _, raw = _http_request(port, "GET", "/api/archive/aaoi-v2")
        aaoi = json.loads(raw)
        if status != 200 or aaoi["unreproducible"] is not True or aaoi["bars"] is not None:
            fail(f"http aaoi {status}")

        status, _, raw = _http_request(
            port,
            "POST",
            "/api/run",
            json.dumps({"book": "legacy", "blackout": "none"}).encode("utf-8"),
        )
        official = json.loads(raw)
        if status != 200 or official["official"] is not True or official["summary"]["trades"] != 56:
            fail(f"http official run {status} {official.get('summary')}")

        for label, payload in (
            ("two params", json.dumps({"stop": STOP * 2, "target": TARGET * 2}).encode("utf-8")),
            ("breaker", json.dumps({"breaker": True}).encode("utf-8")),
            ("borrow", json.dumps({"borrow_annual": 0.01}).encode("utf-8")),
            ("invalid json", b"{bad json"),
            ("non-object json", b"[1, 2, 3]"),
        ):
            status, _, _ = _http_request(port, "POST", "/api/run", payload)
            if status != 400:
                fail(f"http {label} expected 400 got {status}")

        status, headers, raw = _http_request(
            port,
            "POST",
            "/api/export",
            json.dumps({"kind": "official", "blackout": "handover", "format": "json"}).encode("utf-8"),
        )
        exported = json.loads(raw)
        disposition = headers.get("Content-Disposition", "")
        if status != 200 or "OFFICIAL-legacy-handover-report.json" not in disposition:
            fail(f"http official json export {status} {disposition}")
        if exported["official"] is not True or exported["trade_count"] != 38 or exported["summary"]["published_sum_pct"] != 0.369:
            fail(f"http official json body {exported.get('summary')}")

        status, headers, _ = _http_request(
            port,
            "POST",
            "/api/export",
            json.dumps({"kind": "corrected", "blackout": "none", "format": "summary_csv"}).encode("utf-8"),
        )
        disposition = headers.get("Content-Disposition", "")
        if status != 200 or "NOT-OFFICIAL-corrected-expanding-none-summary.csv" not in disposition:
            fail(f"http corrected summary export {status} {disposition}")

        status, _, _ = _http_request(
            port,
            "POST",
            "/api/export",
            json.dumps({"kind": "corrected", "daily_loss_limit": 0.02, "format": "json"}).encode("utf-8"),
        )
        if status != 400:
            fail(f"http rejected export key expected 400 got {status}")

        status, _, _ = _http_request(
            port,
            "POST",
            "/api/export",
            json.dumps({"kind": "corrected", "format": "csv", "layout": "unknown"}).encode("utf-8"),
        )
        if status != 400:
            fail(f"http invalid layout expected 400 got {status}")

        for book in ("corrected", "legacy"):
            status, _, raw = _http_request(
                port,
                "POST",
                "/api/run",
                json.dumps({"book": book, "blackout": "none", "threshold": 0.5}).encode("utf-8"),
            )
            zero_run = json.loads(raw)
            if status != 200 or zero_run["official"] is not False or zero_run["trades"] != []:
                fail(f"http zero-trade {book} run {status}")
            for fmt in ("csv", "json", "summary_csv"):
                status, headers, raw = _http_request(
                    port,
                    "POST",
                    "/api/export",
                    json.dumps({"kind": book, "blackout": "none", "threshold": 0.5, "format": fmt}).encode("utf-8"),
                )
                disposition = headers.get("Content-Disposition", "")
                if status != 200 or "NOT-OFFICIAL-" not in disposition:
                    fail(f"http zero-trade export {book} {fmt} {status} {disposition}")
                if fmt == "json":
                    body = json.loads(raw)
                    if body["official"] is not False or body["trade_count"] != 0 or body["trades"] != []:
                        fail(f"http zero-trade json {book} {body.get('trade_count')}")
                elif not raw.decode("utf-8").strip():
                    fail(f"http zero-trade csv empty header {book} {fmt}")

        status, headers, _ = _http_request(
            port,
            "OPTIONS",
            "/api/run",
            headers={"Origin": "http://127.0.0.1:5173"},
        )
        if status != 204 or headers.get("Access-Control-Allow-Origin") != "http://127.0.0.1:5173":
            fail(f"http allowed origin cors {status} {headers}")

        status, headers, _ = _http_request(
            port,
            "OPTIONS",
            "/api/run",
            headers={"Origin": "https://evil.example"},
        )
        if status != 204 or "Access-Control-Allow-Origin" in headers:
            fail(f"http disallowed origin cors {status} {headers}")

        status, _, _ = _http_request(port, "GET", "/api/does-not-exist")
        if status != 404:
            fail(f"http unknown api expected 404 got {status}")
    finally:
        server.shutdown()
        server.server_close()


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
    expected = {0.03: 3.18, 0.05: 0.98, 0.10: -4.52}
    for cost, net in expected.items():
        row = grid[cost]
        if row["net_pct_2dp"] != net or row["trades"] != 55:
            fail(f"fee grid {row}")
        if row["engine_grid_pct"] != row["net_pct"]:
            fail(f"commission_grid diverged {row}")
    wins = [diagnostic["fills"]["stop"]["by_cost"][key]["wins"] for key in ("0.0003", "0.0005", "0.0010")]
    if wins != [27, 24, 22]:
        fail(f"fee win counts changed unexpectedly {wins}")
    close = diagnostic["fills"]["close"]["by_cost"]["0.0003"]
    if close["net_pct"] != 3.1217 or close["trades"] != 55:
        fail(f"close fill {close}")
    if diagnostic["exit_price_differs"] != 35:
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
    if cold["fee_grid_stop"][0]["net_pct_2dp"] != 3.18:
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

    rules = workspace["constants"]["rules"]
    if rules["stop"] != STOP or rules["target"] != TARGET or rules["hold"] != HOLD_BARS:
        fail(f"page defaults drifted from the engine {rules}")
    if rules["threshold"] != THRESH_FLOOR or rules["cap_multiple"] != CAP_MULTIPLE:
        fail(f"threshold or cap multiple drifted {rules}")
    if rules["legacy_cap_mode"] != CAP_SAME_SESSION or rules["corrected_cap_mode"] != CAP_EXPANDING:
        fail(f"cap defaults drifted {rules}")
    if list(rules["cap_modes"]) != list(CAP_MODES) or "prior_day" in rules["cap_modes"]:
        fail(f"cap modes {rules['cap_modes']}")
    if workspace["constants"]["stop"] != STOP or workspace["constants"]["hold"] != HOLD_BARS:
        fail("flat constants drifted")

    def modes_of(pair):
        return {row["cap_mode"]: row for row in pair["modes"]}

    legacy_pair = modes_of(none["cap_rerun"])
    if legacy_pair["same_session"]["official"] is not True or legacy_pair["same_session"]["trades"] != 56:
        fail(f"legacy same_session cap {legacy_pair['same_session']}")
    if legacy_pair["same_session"]["net_pct_2dp"] != 0.03 or legacy_pair["same_session"]["net_pct"] != none["summary"]["net_pct"]:
        fail(f"legacy same_session net {legacy_pair['same_session']}")
    expanding = legacy_pair["expanding"]
    if expanding["official"] is not False or expanding["role"] != "diagnostic":
        fail("legacy expanding labeled official")
    if expanding["trades"] == 56 and expanding["net_pct_2dp"] == 0.03:
        fail("legacy expanding matched the official book")
    if expanding["trades"] != 55 or expanding["net_pct_2dp"] != 2.25:
        fail(f"legacy expanding wiring {expanding}")
    if none["cap_rerun"]["official"] is not False or none["cap_rerun"]["source"] != "engine.legacy.rerun_cap_modes":
        fail("legacy cap pair source")

    handover_pair = modes_of(handover["cap_rerun"])
    if handover_pair["same_session"]["official"] is not True or handover_pair["same_session"]["trades"] != 38:
        fail(f"handover same_session {handover_pair['same_session']}")
    if handover_pair["same_session"]["net_pct_2dp"] != 0.37:
        fail(f"handover same_session net {handover_pair['same_session']}")
    if handover_pair["expanding"]["official"] is not False or handover_pair["expanding"]["trades"] == 38 and handover_pair["expanding"]["net_pct_2dp"] == 0.37:
        fail(f"handover expanding looked official {handover_pair['expanding']}")

    corrected_pair = modes_of(diagnostic["cap_rerun"])
    if corrected_pair["expanding"]["official"] is not False or corrected_pair["expanding"]["trades"] != 55:
        fail(f"corrected expanding {corrected_pair['expanding']}")
    if corrected_pair["expanding"]["net_pct_2dp"] != 3.18:
        fail(f"corrected expanding net {corrected_pair['expanding']}")
    same_corrected = corrected_pair["same_session"]
    if same_corrected["official"] is not False or same_corrected["role"] != "diagnostic":
        fail("corrected same_session labeled official")
    if same_corrected["net_pct_2dp"] == 0.03 or same_corrected["trades"] == 56 and same_corrected["net_pct_2dp"] == 0.03:
        fail("corrected same_session was presented as the official book")
    if diagnostic["cap_rerun"]["source"] != "engine.backtest.rerun_cap_modes":
        fail(diagnostic["cap_rerun"]["source"])
    if diagnostic["rules"]["locked"] is not True or diagnostic["rules"]["cap_mode"] != CAP_EXPANDING:
        fail(f"diagnostic rules {diagnostic['rules']}")
    if diagnostic["breaker"] != "off":
        fail("breaker was wired")

    explicit = service.run_request(
        {
            "blackout": "none",
            "enforce_warmup": True,
            "book": "corrected",
            "stop": STOP,
            "target": TARGET,
            "hold": HOLD_BARS,
            "threshold": THRESH_FLOOR,
            "cap_mode": CAP_EXPANDING,
            "cap_multiple": CAP_MULTIPLE,
        }
    )
    if explicit["official"] or explicit["trade_count"] != 55 or explicit["rules"]["locked"] is not True:
        fail(f"explicit locked corrected {explicit['trade_count']} {explicit['rules']}")
    if explicit["rules"]["deviations"]:
        fail(f"locked values counted as deviations {explicit['rules']['deviations']}")
    explicit_nets = [row["net_stop_by_cost"]["0.0003"] for row in explicit["trades"]]
    diagnostic_nets = [row["net_stop_by_cost"]["0.0003"] for row in diagnostic["trades"]]
    if explicit_nets != diagnostic_nets:
        fail("explicit locked kwargs moved the corrected book")

    legacy_locked = service.run_request(
        {
            "book": "legacy",
            "blackout": "none",
            "stop": STOP,
            "target": TARGET,
            "hold": HOLD_BARS,
            "threshold": THRESH_FLOOR,
            "cap_mode": CAP_SAME_SESSION,
        }
    )
    if legacy_locked["official"] is not True or legacy_locked["summary"]["trades"] != 56:
        fail(f"legacy locked run {legacy_locked.get('summary')}")
    if legacy_locked["summary"]["net_pct_2dp"] != 0.03 or legacy_locked["replay_matches_file"] is not True:
        fail("legacy locked run left the official file")
    if legacy_locked["rules"]["locked"] is not True:
        fail(legacy_locked["rules"])

    legacy_expanding = service.run_request({"book": "legacy", "blackout": "none", "cap_mode": CAP_EXPANDING})
    if legacy_expanding["official"] is not False or legacy_expanding["summary"]["net_pct_2dp"] == 0.03 and legacy_expanding["summary"]["trades"] == 56:
        fail(f"expanding legacy run looked official {legacy_expanding['summary']}")
    if legacy_expanding["chart_vwap"] != "expanding_legacy":
        fail(legacy_expanding["chart_vwap"])

    one_change = service.run_request({"book": "legacy", "blackout": "handover", "hold": HOLD_BARS + 1})
    if one_change["official"] is not False or one_change["rules"]["deviations"] != ["hold"]:
        fail(f"one-parameter rerun {one_change['rules']} official={one_change['official']}")
    if one_change["rules"]["cap_mode"] != CAP_SAME_SESSION or one_change["rules"]["stop"] != STOP:
        fail("one-parameter rerun moved a field that was left at the default")

    for label, body in (
        ("two parameters", {"stop": STOP * 2, "target": TARGET * 2}),
        ("prior_day", {"cap_mode": "prior_day"}),
        ("borrow", {"borrow_annual": 0.01}),
        ("breaker", {"breaker": {"daily_loss": 0.01}}),
        ("circuit_breaker", {"circuit_breaker": True}),
        ("daily_loss_limit", {"daily_loss_limit": 0.02}),
        ("consecutive_stop_limit", {"consecutive_stop_limit": 2}),
        ("cap sweep", {"cap_multiple": 1}),
        ("bad stop", {"stop": 0}),
        ("bad hold", {"hold": 0}),
    ):
        try:
            service.run_request(body)
        except ValueError:
            continue
        fail(f"{label} was accepted")

    capped = service.run_request({"book": "corrected", "cap_multiple": CAP_MULTIPLE})
    if not capped["rules"]["locked"] or capped["trade_count"] != 55:
        fail("engine-default cap_multiple was treated as a sweep")

    off_json_name, off_json_text, off_json_ct = service.export_report(
        {"kind": "official", "blackout": "none", "format": "json"}
    )
    if not off_json_name.startswith("OFFICIAL-") or not off_json_name.endswith(".json") or "json" not in off_json_ct:
        fail(f"official json export {off_json_name} {off_json_ct}")
    off_report = json.loads(off_json_text)
    if off_report["official"] is not True or off_report["trade_count"] != 56 or len(off_report["trades"]) != 56:
        fail(f"official none json {off_report['official']} {off_report['trade_count']}")
    if off_report["summary"]["published_sum_pct"] != 0.034 or off_report["summary"]["source_column"] != "net_pct":
        fail(f"official none json summary {off_report['summary']}")
    if off_report["borrow_annual"] != 0 or off_report["feed"] != "yahoo" or not off_report["snapshot_sha256"]:
        fail(f"official none json identity {off_report['snapshot_sha256']}")

    ho_name, ho_text, _ = service.export_report({"kind": "official", "blackout": "handover", "format": "json"})
    ho_report = json.loads(ho_text)
    if not ho_name.startswith("OFFICIAL-") or ho_report["official"] is not True or ho_report["trade_count"] != 38:
        fail(f"official handover json {ho_name} {ho_report['trade_count']}")
    if ho_report["summary"]["published_sum_pct"] != 0.369:
        fail(f"official handover json sum {ho_report['summary']}")

    corr_name, corr_text, _ = service.export_report({"kind": "corrected", "blackout": "none", "format": "json"})
    corr_report = json.loads(corr_text)
    if not corr_name.startswith("NOT-OFFICIAL-") or corr_report["official"] is not False:
        fail(f"corrected json flagged official {corr_name}")
    if corr_report["summary"]["source_column"] != "net_stop" or corr_report["summary"]["published_sum_pct"] != 3.1828:
        fail(f"corrected json summary {corr_report['summary']}")
    if corr_report["summary"]["close_published_sum_pct"] != 3.1217:
        fail(f"corrected json close summary {corr_report['summary']}")
    corr_grid = {row["cost_pct"]: row["net_pct"] for row in corr_report["summary"]["fee_grid_stop"]}
    if corr_grid != {0.03: 3.1828, 0.05: 0.9828, 0.10: -4.5172}:
        fail(f"corrected json fee grid {corr_grid}")

    exp_name, exp_text, _ = service.export_report(
        {"kind": "legacy", "blackout": "none", "cap_mode": CAP_EXPANDING, "format": "summary_csv"}
    )
    if not exp_name.startswith("NOT-OFFICIAL-") or not exp_name.endswith("-summary.csv"):
        fail(f"expanding summary csv {exp_name}")
    exp_lines = exp_text.strip().splitlines()
    if len(exp_lines) != 2 or "snapshot_sha256" not in exp_lines[0] or not exp_lines[1].startswith("False,"):
        fail(f"expanding summary csv content {exp_lines}")

    for bad_export in (
        {"kind": "corrected", "daily_loss_limit": 0.02, "format": "json"},
        {"kind": "corrected", "breaker": True, "format": "json"},
        {"kind": "corrected", "borrow_annual": 0.01, "format": "json"},
        {"kind": "corrected", "format": "csv", "layout": "bad"},
    ):
        try:
            service.export_report(bad_export)
        except ValueError:
            continue
        fail(f"rejected export key accepted {bad_export}")

    # Dynamic rerun cache stays bounded by _RERUN_CACHE_MAX.
    for step in range(service._RERUN_CACHE_MAX + 5):
        service._rerun_cache_set(f"synthetic-test-{step}", step)
    if len(service._RERUN_CACHE) > service._RERUN_CACHE_MAX:
        fail(f"rerun cache exceeded cap {len(service._RERUN_CACHE)}")
    for step in range(service._RERUN_CACHE_MAX + 5):
        service._RERUN_CACHE.pop(f"synthetic-test-{step}", None)

    check_http()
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
