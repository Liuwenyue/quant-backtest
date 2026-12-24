"""Cryptographic rule freeze for strict-library ICT 2022 and Al Brooks engines.

Completely independent from ``paper/fangfangtu_freeze.py`` and
``docs/fangfangtu-results/v15_freeze.json`` so the V15 freeze lock remains
untouched. Any edit to ``engine/ict_2022_library.py``,
``engine/brooks_library.py``, or shared execution/cost modules trips
``LibraryFreezeViolationError``.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from engine.brooks_library import (
    EMA_ALPHA,
    H1_BARS,
    MAX_PULLBACK_BARS,
    MIN_ROOM_R,
    MIN_SWING_PCT,
)
from engine.constants import COST_PER_SIDE, TICK_SIZE
from engine.fangfangtu import DEFAULT_SYMBOLS
from engine.fangfangtu_batch import digest
from engine.fangfangtu_patterns import RISK
from engine.ict_2022_library import WINDOW_AM, WINDOW_PM

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_LIBRARY_FREEZE_PATH = REPO_ROOT / "docs/library-results/library_freeze.json"
RESEARCH_END_DATE = "2026-12-17"

TRACKED_LIBRARY_VERSIONS = (
    "ICT_LIB_1R",
    "ICT_LIB_2R",
    "BROOKS_RUNNER",
    "BLEND_50_50",
)

FROZEN_SOURCE_FILES = (
    "engine/ict_2022_library.py",
    "engine/brooks_library.py",
    "engine/constants.py",
    "engine/costs.py",
    "engine/stress.py",
    "engine/fangfangtu_patterns.py",
    "engine/fangfangtu_timing.py",
)

LIBRARY_PREREGISTERED_CRITERIA = {
    "min_forward_sessions": 120,
    "min_combined_trades": 30,
    "require_net_positive_after_fee": True,
    "require_net_positive_after_1c_slip": True,
    "require_net_without_best_positive": True,
    "max_daily_drawdown": 0.02,
}


class LibraryFreezeViolationError(RuntimeError):
    """Raised when strict-library engine code or constants diverge from the freeze lock."""


def _canonical_sha256(payload: dict) -> str:
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def library_source_hashes(repo_root: Path = REPO_ROOT) -> dict[str, str]:
    hashes = {}
    for rel in FROZEN_SOURCE_FILES:
        path = repo_root / rel
        if not path.is_file():
            raise LibraryFreezeViolationError(f"Missing frozen source file: {rel}")
        hashes[rel] = digest(path)
    return hashes


def build_library_freeze(*, repo_root: Path = REPO_ROOT) -> dict:
    """Build deterministic SHA-256 lock manifest for ICT_LIB and BROOKS_LIB."""
    body = {
        "schema": "library_strict_freeze_v1",
        "primary_versions": ["ICT_LIB_1R", "BROOKS_RUNNER"],
        "blend_version": "BLEND_50_50",
        "blend_weights": {"ICT_LIB_1R": 0.5, "BROOKS_RUNNER": 0.5},
        "tracked_versions": list(TRACKED_LIBRARY_VERSIONS),
        "default_symbols": list(DEFAULT_SYMBOLS),
        "research_end_date": RESEARCH_END_DATE,
        "risk_budget": RISK,
        "cost_per_side": COST_PER_SIDE,
        "tick_size": TICK_SIZE,
        "ict_params": {
            "window_am": [min(WINDOW_AM), max(WINDOW_AM)],
            "window_pm": [min(WINDOW_PM), max(WINDOW_PM)],
            "variants": ["ICT_LIB_1R", "ICT_LIB_2R"],
        },
        "brooks_params": {
            "ema_alpha": EMA_ALPHA,
            "h1_bars": H1_BARS,
            "max_pullback_bars": MAX_PULLBACK_BARS,
            "min_room_r": MIN_ROOM_R,
            "min_swing_pct": MIN_SWING_PCT,
            "variants": ["BROOKS_RUNNER"],
        },
        "source_sha256": library_source_hashes(repo_root),
        "preregistered_criteria": dict(LIBRARY_PREREGISTERED_CRITERIA),
    }
    body["freeze_sha256"] = _canonical_sha256(body)
    return body


def write_library_freeze(path: Path = DEFAULT_LIBRARY_FREEZE_PATH) -> dict:
    """Create the freeze lock once. Refuses to silently overwrite an existing lock."""
    path = Path(path)
    if path.exists():
        raise FileExistsError(
            f"Library freeze manifest already exists at {path}. "
            "Do not silently overwrite a locked forward protocol."
        )
    manifest = build_library_freeze()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(manifest, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return manifest


def verify_library_freeze(path: Path = DEFAULT_LIBRARY_FREEZE_PATH) -> dict:
    """Assert that live strict-library engine code and constants match the frozen lock."""
    path = Path(path)
    if not path.exists():
        raise LibraryFreezeViolationError(f"Missing library freeze manifest: {path}")
    locked = json.loads(path.read_text(encoding="utf-8"))
    recorded_hash = locked.get("freeze_sha256")
    without_hash = {k: v for k, v in locked.items() if k != "freeze_sha256"}
    if not recorded_hash or _canonical_sha256(without_hash) != recorded_hash:
        raise LibraryFreezeViolationError(
            f"Library freeze manifest self-hash mismatch in {path}"
        )

    current = build_library_freeze()
    for field in sorted((locked.keys() | current.keys()) - {"freeze_sha256"}):
        if (
            field not in locked
            or field not in current
            or locked[field] != current[field]
        ):
            raise LibraryFreezeViolationError(
                f"Library freeze violation: {field} changed since freeze"
            )
    return locked
