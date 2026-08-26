"""The incidents the mocks serve, one module each.

Both mocks serve every scenario at once, so several alerts can be raised in one session. That works because
a scenario is bounded in time: outside its own window it contributes routine traffic and healthy values, and
the windows are kept far enough apart that one incident never lands in another's baselines.

Every scenario module is data only — the sampling below is shared:

    ALERT                    when the alert fires
    BROKE_AT, BROKEN_FOR     when each service turns, and for how long
    METRICS, ROUTINE, NOVEL  what the backends return
    EXPECTED                 what a good answer looks like
"""

from __future__ import annotations

from datetime import datetime
from types import ModuleType

from . import node_lag, pool_exhaustion

ALL: tuple[ModuleType, ...] = (pool_exhaustion, node_lag)

# metric -> job. Merged, so a metric may appear in more than one scenario;
# which values it takes is decided by time, in `value_at`.
METRICS = {name: spec["job"] for s in ALL for name, spec in s.METRICS.items()}

SOURCETYPES = sorted({sourcetype for s in ALL for sourcetype in s.ROUTINE})


def value_at(metric: str, when: datetime) -> float:
    """The metric's value, broken if some scenario has it broken at `when`."""
    healthy = None
    for scenario in ALL:
        spec = scenario.METRICS.get(metric)
        if not spec:
            continue
        if healthy is None:
            healthy = spec["values"][0]
        start, end = _window(scenario, spec["job"])
        if start <= when <= end:
            return float(spec["values"][1])
    return 0.0 if healthy is None else float(healthy)


def since_onset(sourcetype: str, when: datetime) -> int:
    """Seconds this sourcetype's service has been broken, 0 before it turns.

    Lag has to grow: a figure drawn at random contradicts the next line, and the agent reads them together.
    """
    starts = [_window(s, sourcetype.removeprefix("k8s:"))[0] for s in ALL if sourcetype in s.ROUTINE]
    return max([int((when - start).total_seconds()) for start in starts if when >= start] or [0])


def templates(sourcetype: str, when: datetime) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """Routine lines for this sourcetype, and the novel ones firing at `when`.

    Routine is the union across scenarios, so a baseline window looks the same whichever incident it belongs
    to. Novel comes only from a scenario that is actually broken then, which is what makes it score.
    """
    routine: list[tuple[str, str]] = []
    novel: list[tuple[str, str]] = []
    for scenario in ALL:
        for line in scenario.ROUTINE.get(sourcetype, []):
            if line not in routine:
                routine.append(line)
        start, end = _window(scenario, sourcetype.removeprefix("k8s:"))
        if start <= when <= end:
            novel += scenario.NOVEL.get(sourcetype, [])
    return routine, novel


def _window(scenario: ModuleType, service: str) -> tuple[datetime, datetime]:
    """When `service` is broken in `scenario`. Anything unlisted breaks with the alert."""
    start = scenario.BROKE_AT.get(service, scenario.ALERT)
    return start, start + scenario.BROKEN_FOR
