# Runbooks

Known failure modes and how to tell them apart. Owned by whoever owns the
service, not by whoever owns the bot — extend this rather than asking for a
longer system prompt.

Match on the signals. If none match, say so and reason from first principles.

## A deploy landed in the window

**Signals:** `deploys` shows a release inside the window.

**Do:** diff it before anything else — `git diff <previous>..<current>` in that
service's directory, using the commit of the release before the window. Name
the specific changed line you think is responsible.

**Say:** that correlation is not proof. But still rank it first when the timing
fits: it is right most of the time and cheap to reverse.

**Do not:** stop at "there was a deploy". A deploy you cannot tie to a
mechanism is a lead, not a cause.

## Connection pool or client exhaustion

**Signals:** `pool exhausted`, `no idle connections`, upstream timeouts that
start abruptly; saturation metric pinned at its limit.

**Do:** read the acquire path. The question is what the code does when the
pool is empty — block with a timeout, fail fast, or open a new connection?
Fail-fast turns a brief spike into a visible outage, and the fix is different
in each case. Check whether a deploy changed the pool size.

**Do not:** assume the pool size is the problem. Exhaustion is as often
demand-side (slower upstream, connections held longer) as supply-side.

## Node behind, behind a proxy

**Signals:** proxy logs upstream timeouts while the node itself answers;
divergence between nodes.

**Do:** query each endpoint separately. One lagging node behind a round-robin
proxy looks exactly like intermittent failure. Confirm whether the proxy is
failing over or pinning.

**Do not:** conclude "node down" from proxy logs alone.

## Parser rejecting new input shapes

**Signals:** errors mentioning deserialize, discriminator, unknown field or
unknown instruction — novel against baseline; throughput drops but ingestion
continues.

**Do:** grep the parser for the constant in the error. Check whether an
upstream producer changed shape. A third-party upgrade is invisible in our own
deploy history and is the classic cause when nothing of ours deployed.

## Consumer lag climbing

**Signals:** queue or consumer lag rising.

**Do:** distinguish. Uniform lag across partitions means the consumer is
globally slow or the producer sped up. Lag on one partition means a stuck key
range, likely a poison message — find the offset and read the code path that
handles it. Check whether the retry sits inside or outside the poll loop:
inside means one bad message blocks that partition indefinitely.

## Nothing of ours changed

**Signals:** no deploys, no novel log signatures, but the metric turned.

**Do:** look outward — an upstream dependency, a quota or rate limit, a
certificate expiry, a disk or memory ceiling, a scheduled job, a change in
input volume. Check the onset shape: a step usually means a config or
deployment change somewhere; a ramp usually means saturation.
