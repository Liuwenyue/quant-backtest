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
SUITES = {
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
):
    flags = {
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

    def allowed(self, info):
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


def config(name):
    family = name.split(".")[0].split("_")[0]
    multi = family in ("V10", "V11", "V12")
    return StrategyConfig(
        name=name,
        family=family,
        stage=5 if multi else STAGES.get(name, 0),
        cross=name.endswith("_cross"),
        patient=name in v12.PATIENT,
        fixed=name in v12.FIXED,
        runner=name in v11.RUNNERS,
        styled=name in v10.STYLED,
        cost_filter=multi or name in FILTERED,
    )


STRATEGIES = {name: config(name) for versions in SUITES.values() for name in versions}
