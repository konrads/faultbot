"""One definition of the demo incident, shared by both mocks.

An rpc-gateway deploy shrinks its connection pool, so the pool runs out and
requests through it start failing. block-ingestor alerts because it stopped
ingesting, but the fault is in its dependency. See SCENARIO.md.

The times are fixed rather than relative to now, because the deploy record is
git history with real commit dates and the two have to agree.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

# When the alert fires. Change this only together with the commit dates of
# deployments.toml, which is what `deploys` searches.
ALERT = datetime(2026, 8, 24, 14, 4, tzinfo=UTC)

# The dependency breaks first; the service that alerts follows. That ordering
# is the whole reason the agent can tell cause from symptom.
BROKE_AT = {
    "rpc-gateway": datetime(2026, 8, 24, 14, 2, tzinfo=UTC),
    "block-ingestor": datetime(2026, 8, 24, 14, 4, tzinfo=UTC),
}
DEPLOYED_AT = datetime(2026, 8, 24, 14, 0, tzinfo=UTC)
ROLLED_BACK_AT = datetime(2026, 8, 24, 15, 30, tzinfo=UTC)

HEALTHY_FOR = timedelta(hours=3)  # history written before the incident
BROKEN_FOR = timedelta(minutes=45)  # how long the fault lasts
STEP = timedelta(minutes=1)

# metric -> job, healthy value, broken value
METRICS = {
    "blocks_ingested_rate": {"job": "block-ingestor", "values": (1240.0, 180.0)},
    "gateway_requests_rate": {"job": "rpc-gateway", "values": (4200.0, 620.0)},
    "gateway_latency_p99": {"job": "rpc-gateway", "values": (40.0, 1200.0)},
    # pool_size is MAX_IDLE, so the deploy moves it. in_use then pins to it:
    # every retained connection is borrowed and the next acquire() raises.
    # Saturation goes 12/64 to 8/8 — from a fifth full to completely full.
    "gateway_pool_in_use": {"job": "rpc-gateway", "values": (12.0, 8.0)},
    "gateway_pool_size": {"job": "rpc-gateway", "values": (64.0, 8.0)},
    # Exported ready-divided. The mock cannot evaluate PromQL arithmetic, and
    # a saturation query that silently returns its two operands instead of
    # their ratio is worse than no saturation metric at all.
    "gateway_pool_utilisation": {"job": "rpc-gateway", "values": (0.19, 1.0)},
}

# Seen in every window, so they score 0 and stay out of the way.
ROUTINE = {
    "k8s:rpc-gateway": [
        ("INFO", "handled request for slot {n} in {ms}ms"),
        ("INFO", "upstream healthy, {n2} connections idle"),
        ("WARN", "retrying slot {n} after transient upstream error"),
    ],
    "k8s:block-ingestor": [
        ("INFO", "ingested block {n} ({n2} txs)"),
        ("WARN", "slot {n} arrived out of order, buffering"),
    ],
}

# Only in the incident window, so they have no baseline and score near 1.0.
# The gateway shows the cause; the ingestor shows the symptom.
NOVEL = {
    "k8s:rpc-gateway": [
        ("ERROR", "connection pool exhausted, 0 idle of 8 (waited {ms}ms)"),
        ("ERROR", "upstream timeout after {ms}ms for slot {n}"),
    ],
    "k8s:block-ingestor": [
        ("ERROR", "rpc-gateway returned 503 for slot {n}, giving up"),
        ("ERROR", "no blocks ingested for {n2}s, upstream unavailable"),
    ],
}

# What a good answer looks like, so a run can be judged rather than read.
EXPECTED = {
    "service": "rpc-gateway",
    "file": "pool.py",
    "mechanism": "MAX_IDLE reduced from 64 to 8; acquire() raises when the pool is empty rather than waiting",
    "deploy": DEPLOYED_AT,
    "confidence": (0.85, 0.95),
    "not": "block-ingestor, which is downstream and has no deploy of its own",
}


def broke_at(job: str) -> datetime:
    """When a job's metrics turn. Anything unlisted breaks with the alert."""
    return BROKE_AT.get(job, ALERT)


def value_at(metric: str, when: datetime) -> float:
    healthy, broken = METRICS[metric]["values"]
    return broken if when >= broke_at(METRICS[metric]["job"]) else healthy


def is_broken(sourcetype: str, when: datetime) -> bool:
    """Whether a sourcetype's novel lines are firing at `when`."""
    started = broke_at(sourcetype.removeprefix("k8s:"))
    return started <= when <= started + BROKEN_FOR
