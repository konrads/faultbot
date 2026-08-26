# Traps

Mistakes made here before. Not a list of what can go wrong — reason from the
evidence, and use these to avoid repeating one.

Owned by whoever owns the service. Extend it as you learn.

## A deploy in the window

A deploy you cannot tie to a changed line is a lead, not a cause. Do not stop
at "there was a deploy".

## Pool or client exhaustion

Do not assume the pool size is the problem. Exhaustion is as often
demand-side — a slower upstream, connections held longer — as supply-side.

## A node behind a proxy

One lagging node behind a round-robin proxy looks exactly like intermittent
failure. Query each endpoint separately, and confirm whether the proxy fails
over or pins. Do not conclude "node down" from proxy logs alone.

## A parser rejecting new input

A third-party upgrade is invisible in our own deploy history, and is the
usual answer when nothing of ours shipped.

## Consumer lag on one partition

Check whether the retry sits inside or outside the poll loop. Inside, one bad
message blocks that partition indefinitely.

# Postmortem format

Use this only when asked for a postmortem or write-up. Sections in this order:

**Summary** — three sentences, no jargon. What broke, for how long, why.

**Timeline** — UTC, one line per event, each citing what it came from (a tool,
a log signature, a deploy). Start before the onset, end at recovery.

**Root cause** — with `file:line`. Not "the deploy broke it" but what the
changed code does differently, and why that produces the symptom.

**Contributing factors** — what made it worse or slower to find. Missing
alerting, a retry that amplified load, a dashboard that lied.

**Impact** — measured rather than estimated where possible. Duration, and
what was degraded or lost.

**What went well** — genuinely, not filler. Fast detection, a clean rollback,
good logging.

**Action items** — each with an owner and a concrete change. Never "be more
careful" or "add monitoring"; instead "alert when pool saturation exceeds 80%
for 5 minutes".

Blameless: name systems and code paths, never people. "The deploy reduced the
pool size", not "alice reduced the pool size". If you do not know something,
write UNKNOWN rather than filling the gap.
