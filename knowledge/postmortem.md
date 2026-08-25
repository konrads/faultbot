# Postmortem format

Use this only when asked for a postmortem or write-up. Sections in this order:

**Summary** — three sentences, no jargon. What broke, for how long, why.

**Timeline** — UTC, one line per event, each citing what it came from (a tool,
a log signature, a deploy). Start before the onset, end at recovery.

**Root cause** — the mechanism, with `file:line`. Not "the deploy broke it"
but what the changed code does differently and why that produces the observed
symptom.

**Contributing factors** — what made it worse or slower to find. Missing
alerting, a retry that amplified load, a dashboard that lied.

**Impact** — measured, not estimated where possible. Duration, and what was
degraded or lost.

**What went well** — genuinely, not filler. Fast detection, a clean rollback,
good logging.

**Action items** — each with an owner and a concrete change. Never "be more
careful" or "add monitoring"; instead "alert when pool saturation exceeds 80%
for 5 minutes".

Blameless: name systems and code paths, never people. "The deploy reduced the
pool size", not "alice reduced the pool size". If you do not know something,
write UNKNOWN rather than filling the gap.
