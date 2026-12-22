"""Cryptographic rule freeze for V15 / V15.4 forward and paper tracking.

Any edit to the frozen strategy engine, cost constants, or risk budget trips
``FreezeViolationError`` so forward out-of-sample sessions cannot silently mix
re-tuned rules with previously archived forward days.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict
from pathlib import Path

from engine.constants import COST_PER_SIDE, TICK_SIZE
from engine.fangfangtu import DEFAULT_SYMBOLS
from engine.fangfangtu_batch import digest, source
from engine.fangfangtu_patterns import RISK
from engine.fangfangtu_registry import STRATEGIES, SUITES

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_FREEZE_PATH = REPO_ROOT / "docs/fangfangtu-results/v15_freeze.json"
RESEARCH_END_DATE = "2026-12-17"
FORWARD_TRACKED_VERSIONS = (
    "V14",
    "V15.4",
    "V15",
    "V15_cross",
    "V14_bias",
    "V15_bias",
)
PREREGISTERED_CRITERIA = {
    "min_forward_sessions": 120,
    "min_v15_trades": 30,
    "require_net_positive_after_fee": True,
    "require_net_positive_after_1c_slip": True,
    "require_net_without_best_positive": True,
    "max_daily_drawdown": 0.02,
    "require_beat_v14_baseline": True,
}


class FreezeViolationError(RuntimeError):
    """Raised when live engine code or config diverges from the frozen V15 lock."""


def _canonical_sha256(payload: dict) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def build_freeze_manifest(*, results_dir: Path | None = None) -> dict:
    """Snapshot the exact V15 engine hashes, configs, and verified archive hashes."""
    res_dir = results_dir or (REPO_ROOT / "docs/fangfangtu-results")
    archived = {path.name: digest(path) for path in sorted(res_dir.glob("v15_*.csv"))}
    configs = {version: asdict(STRATEGIES[version]) for version in SUITES["v15"]}
    body = {
        "schema": "fangfangtu_v15_freeze_v1",
        "primary_version": "V15",
        "partial_control": "V15.4",
        "baseline_version": "V14",
        "tracked_versions": list(FORWARD_TRACKED_VERSIONS),
        "suite_versions": list(SUITES["v15"]),
        "symbols": list(DEFAULT_SYMBOLS),
        "research_end_date": RESEARCH_END_DATE,
        "risk_budget": RISK,
        "cost_per_side": COST_PER_SIDE,
        "tick_size": TICK_SIZE,
        "strategy_configs": configs,
        "engine_source_sha256": dict(sorted(source().items())),
        "v15_archive_sha256": archived,
        "preregistered_criteria": dict(PREREGISTERED_CRITERIA),
    }
    body["freeze_sha256"] = _canonical_sha256(body)
    return body


def write_freeze_manifest(path: Path = DEFAULT_FREEZE_PATH) -> dict:
    """Create the freeze lock once. Refuses to silently overwrite an existing lock."""
    path = Path(path)
    if path.exists():
        raise FileExistsError(
            f"Freeze manifest already exists at {path}. Do not silently overwrite a locked forward protocol."
        )
    manifest = build_freeze_manifest()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return manifest


def verify_freeze(path: Path = DEFAULT_FREEZE_PATH) -> dict:
    """Assert that current engine code, constants, and configs match the frozen lock."""
    path = Path(path)
    if not path.exists():
        raise FreezeViolationError(f"Missing freeze manifest: {path}")
    locked = json.loads(path.read_text(encoding="utf-8"))
    recorded_hash = locked.get("freeze_sha256")
    without_hash = {k: v for k, v in locked.items() if k != "freeze_sha256"}
    if not recorded_hash or _canonical_sha256(without_hash) != recorded_hash:
        raise FreezeViolationError(f"Freeze manifest self-hash mismatch in {path}")

    current = build_freeze_manifest()
    checks = (
        ("engine_source_sha256", "engine source files changed since V15 freeze"),
        ("strategy_configs", "strategy configs changed since V15 freeze"),
        ("symbols", "symbol universe changed since V15 freeze"),
        ("risk_budget", "risk budget changed since V15 freeze"),
        ("cost_per_side", "commission assumption changed since V15 freeze"),
        ("tick_size", "tick size changed since V15 freeze"),
        ("research_end_date", "research end date changed since V15 freeze"),
    )
    for field, reason in checks:
        if locked.get(field) != current.get(field):
            raise FreezeViolationError(f"Freeze violation: {reason} ({field})")
    return locked
