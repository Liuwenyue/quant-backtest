"""Regime-dependent second entries on the V11_only4 baseline."""

from engine.fangfangtu_v10 import direction, session_ema

BASE = "V11_only4"
STEPS = ("V12.1", "V12.2", "V12.3")
FIXED = ("V12_1R", "V12_1R_cross")
PATIENT = ("V12.3", "V12_exit", "V12_cross", *FIXED)
VERSIONS = (
    "V7",
    "V10.4",
    "V11.6",
    BASE,
    *STEPS,
    "V12_signal",
    "V12_exit",
    "V12_cross",
    *FIXED,
)
FIELDS = ("setup_context", "trend_ok", "reversal_ok")


def assess(signal, side, info):
    """Classify once before activation. The signal is a completed five-minute bar."""
    kind = info["regime"]
    trend = kind in ("tight", "breakout") or (
        kind == "broad" and info["always_in"] == side
    )
    return {
        "setup_context": "trend" if trend else kind,
        "trend_ok": not trend or info["ema_ok"],
        "reversal_ok": trend or (direction(signal) == side and info["recovered"]),
    }


def allowed(info, version):
    if not info["pattern_ok"]:
        return False
    if version == "V12_exit":
        return True
    if version == "V12_signal":
        return info["reversal_ok"]
    return info["trend_ok"] and (version == "V12.1" or info["reversal_ok"])


def lost_ema(closed, side, means=None):
    """Require two contrary bodies closing across the live EMA20, session seeded."""
    if len(closed) < 2:
        return False
    if means is None:
        means = session_ema(closed)
    return all(
        side * (closed[i].c - closed[i].o) < 0 and side * (closed[i].c - means[i]) < 0
        for i in (len(closed) - 2, len(closed) - 1)
    )
