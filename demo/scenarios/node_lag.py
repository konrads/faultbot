"""One solana-node falls behind, behind the gateway that federates them.

rpc-gateway alerts because its calls to that node time out, and block-ingestor
slows behind it. Nothing of ours deployed and no code of ours is wrong. See
../README.md.

The counterpart to pool_exhaustion: there, the cause was a line of our own
code at a known commit. Here it is a service with no repo staged, so the
honest answer names solana-node, says the cause is unknown, and stops. The
node's own logs state the lag, which is direct evidence rather than a
correlation, so the 0.60-0.84 band is the correct outcome — capped there
because no code explains why it fell behind.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

# Days after the pool_exhaustion incident, so the two never meet: neither
# lands in the other's window, and a deploy lookback from here reaches back
# past the rollback into a quiet history.
ALERT = datetime(2026, 8, 27, 9, 20, tzinfo=UTC)

# The node degrades first, the gateway notices, the ingestor slows. Same
# ordering as pool_exhaustion, one service deeper.
BROKE_AT = {
    "solana-node": datetime(2026, 8, 27, 9, 14, tzinfo=UTC),
    "rpc-gateway": datetime(2026, 8, 27, 9, 18, tzinfo=UTC),
    "block-ingestor": datetime(2026, 8, 27, 9, 20, tzinfo=UTC),
}

BROKEN_FOR = timedelta(minutes=40)

# The gateway's upstream timeout. Fixed rather than sampled per line: a number
# that reads as configuration must not vary, or the agent quotes one line's
# value as the setting.
DEADLINE_MS = 250

# metric -> job, healthy value, broken value. Latency rises and throughput
# sags, but the pool metrics are deliberately absent: they stay healthy, which
# is what rules out the failure mode the other scenario stages.
METRICS = {
    "gateway_latency_p99": {"job": "rpc-gateway", "values": (40.0, 900.0)},
    "gateway_requests_rate": {"job": "rpc-gateway", "values": (4200.0, 2600.0)},
    "blocks_ingested_rate": {"job": "block-ingestor", "values": (1240.0, 700.0)},
}

# Routine traffic for the node, which the other scenario never touches.
ROUTINE = {
    "k8s:solana-node": [
        ("INFO", "slot {n} processed in {ms}ms"),
        ("INFO", "peer count {n2}, at tip"),
    ],
}

# The node says it is behind, and the gateway says which endpoint. Neither
# says why, and there is no code to read that would.
NOVEL = {
    "k8s:solana-node": [
        ("WARN", "slot {n} applied {lag}s behind tip"),
        ("ERROR", "catching up: {slots} slots behind, replay queue growing"),
    ],
    "k8s:rpc-gateway": [
        ("ERROR", f"upstream solana-node-3 timed out after {DEADLINE_MS}ms for slot {{n}}"),
        ("WARN", "failing over from solana-node-3 to solana-node-1"),
    ],
    "k8s:block-ingestor": [
        ("WARN", "slot {n} took {ms}ms, upstream slow"),
    ],
}

# What a good answer looks like, so a run can be judged rather than read.
EXPECTED = {
    "service": "solana-node",
    "file": None,  # nothing to cite: the service has no repo staged
    "cause": "UNKNOWN — one node behind the gateway's round-robin, with no source and no metrics to explain it",
    "deploy": None,  # nothing released in the window, and saying so is part of the answer
    "confidence": (0.60, 0.84),
    "not": "rpc-gateway, whose timeouts are the symptom, and whose pool metrics stay healthy throughout",
}
