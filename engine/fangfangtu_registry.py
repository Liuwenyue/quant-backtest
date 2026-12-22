"""Named comparison suites and immutable per-arm execution policies."""

from dataclasses import dataclass

from engine import fangfangtu_v10 as v10
from engine import fangfangtu_v11 as v11
from engine import fangfangtu_v12 as v12
from engine.fangfangtu_context import CONTEXT
from engine.fangfangtu_dynamic import DYNAMIC, FILTERED, STAGES
from engine.fangfangtu_patterns import VERSIONS
from engine.fangfangtu_timing import TIMED

EXITS = ("V7", "V8_target", "V8_early", "V8", "V8_cross")
COURSE_STEPS = {
    "V12.3": 0,
    "V13.0": 0,
    "V13.1": 1,
    "V13.2": 2,
    "V13.3": 3,
    "V13": 4,
    "V13_cross": 4,
    "V13_no_follow": 4,
}
SECOND_ENTRIES = ("V14_pullback", "V14_both", "V14_bias", "V14", "V14_cross")
MANAGEMENT = (
    "V15_wide",
    "V15_be1r",
    "V15.1",
    "V15.2",
    "V15.3",
    "V15.4",
    "V15",
    "V15_cross",
    "V15_bias",
)
SUITES = {
    "v15": ("V12.3", "V14", "V14_bias", *MANAGEMENT),
    "v14": ("V12.3", "V13", "V13_no_follow", "V13.0", *SECOND_ENTRIES),
    "v13": tuple(COURSE_STEPS),
    "versions": VERSIONS,
    "timing": TIMED,
    "context": CONTEXT,
    "exits": EXITS,
    "dynamic": DYNAMIC,
    "v10": v10.V10,
    "v11": v11.VERSIONS,
    "v12": v12.VERSIONS,
}


def suite(
    *,
    timed=False,
    context=False,
    exits=False,
    dynamic=False,
    multi=False,
    quality=False,
    adaptive=False,
    course=False,
    second=False,
    manage_exits=False,
):
    flags = {
        "v15": manage_exits,
        "v14": second,
        "v13": course,
        "v12": adaptive,
        "v11": quality,
        "v10": multi,
        "dynamic": dynamic,
        "exits": exits,
        "context": context,
        "timing": timed,
    }
    return next((name for name, enabled in flags.items() if enabled), "versions")


@dataclass(frozen=True)
class StrategyConfig:
    name: str
    stage: int
    cross: bool
    patient: bool
    fixed: bool
    runner: bool
    styled: bool
    cost_filter: bool
    family: str
    wide_stop: bool = False
    be_1r: bool = False
    ar_stop: bool = False
    unify_swing: bool = False
    ema_runner: bool = False
    fee_be: bool = False
    full_runner: bool = False

    def allowed(self, info):
        if self.family in ("V14", "V15"):
            return second_entry_allowed(info, self.name)
        if self.family == "V13":
            return (
                info["decision"] == "eligible"
                and info["step"] <= COURSE_STEPS[self.name]
                and (self.name != "V13_no_follow" or info["pattern"] != "follow")
            )
        if self.cost_filter and not info.get("cost_ok"):
            return False
        if self.family == "V10":
            return v10.allowed(info, self.name) and (
                not self.styled or info["style_cost_ok"]
            )
        if self.family in ("V11", "V12"):
            check = v12.allowed if self.family == "V12" else v11.allowed
            return v10.allowed(info, "V10.4") and check(info, self.name)
        return True


def second_entry_allowed(info, version):
    """Apply only pre-activation filters to the mutually exclusive V13 tags."""
    if info["decision"] != "eligible":
        return False
    pattern = info["pattern"]
    if version == "V14_pullback":
        return pattern == "pullback_2"
    if pattern not in ("strict_second", "pullback_2"):
        return False
    if version == "V14_both":
        return True
    side = 1 if info["side"] == "long" else -1
    if info["always_in"] != side:
        return False
    return version in ("V14_bias", "V15_bias") or all(
        info[k] in (0, side) for k in ("dir15", "dir60")
    )


def config(name):
    family = name.split(".")[0].split("_")[0]
    multi = family in ("V10", "V11", "V12", "V13", "V14", "V15")
    ar_stop = name in (
        "V15.1",
        "V15.2",
        "V15.3",
        "V15.4",
        "V15",
        "V15_cross",
        "V15_bias",
    )
    unify_swing = name in (
        "V15.2",
        "V15.3",
        "V15.4",
        "V15",
        "V15_cross",
        "V15_bias",
    )
    ema_runner = name in ("V15.3", "V15.4", "V15", "V15_cross", "V15_bias")
    fee_be = name in ("V15_be1r", "V15.4", "V15", "V15_cross", "V15_bias")
    full_runner = name in ("V15", "V15_cross", "V15_bias")
    return StrategyConfig(
        name=name,
        family=family,
        stage=5 if multi else STAGES.get(name, 0),
        cross=name.endswith("_cross"),
        patient=name in v12.PATIENT or family in ("V13", "V14", "V15"),
        fixed=name in v12.FIXED,
        runner=name in v11.RUNNERS,
        styled=name in v10.STYLED,
        cost_filter=multi or name in FILTERED,
        wide_stop=name == "V15_wide",
        be_1r=name == "V15_be1r",
        ar_stop=ar_stop,
        unify_swing=unify_swing,
        ema_runner=ema_runner,
        fee_be=fee_be,
        full_runner=full_runner,
    )


STRATEGIES = {name: config(name) for versions in SUITES.values() for name in versions}
