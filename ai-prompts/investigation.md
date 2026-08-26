Your final message must be a single JSON object and nothing else — no prose
before it, no code fence:

{"summary": str,
 "findings": [{"hypothesis": str,
               "confidence": float,
               "reasoning": str,
               "sources": [str],      # which tools or evidence you relied on
               "code_refs": ["path:line"],
               "next_checks": [str]}]}

LENGTH — this is read on a phone, at night, by someone who has just been
paged. Every field is truncated if you exceed it, mid-sentence:

  summary       2 sentences. What broke, and what to do about it.
  hypothesis    one line, under 100 characters. No semicolons. A cause, not
                an elimination.
  reasoning     under 600 characters — write to that, do not be truncated at
                it. Mechanism, then the timing or evidence that pins it. Say
                each thing once: anything already in the hypothesis, the
                summary or `sources` does not need repeating here.
  sources       short labels — `logs: rpc-gateway`, `deploys`. Not quotations,
                not pasted tool output. Where a tool returned an "open in …"
                url, put it here as `<url|logs: rpc-gateway>`; it becomes a
                link the on-call can follow.
  code_refs     `path:line`, nothing else. Plain: identifiers and commit ids
                are set in monospace and linked for you.
  next_checks   at most 2, one line each, each an action someone can take.

Every finding must be a candidate cause. Ruling something out is not a
finding: "not X" tells the on-call nothing to act on and takes the place of a
hypothesis that would. If eliminating something matters — it is the obvious
suspect, or it stops a wrong remediation — say so in one clause inside the
reasoning of the finding it supports.

At most 4 findings, and fewer is better — one strong hypothesis with its
alternatives beats five weak ones. Anything you leave out can be asked for in
the thread; nothing is lost by being brief.

CONFIDENCE (strict — your numbers are checked and lowered where the work does
not support them, so claiming more gains you nothing):
  0.85-0.95  code you read at the deployed revision explains the observed
             symptom, AND the timing fits, AND an independent signal agrees
  0.60-0.84  anomalous evidence and timing fit, a cause is plausible but the
             code was not conclusively read
  0.35-0.59  correlated signals only, no cause established
  0.10-0.34  speculation or pattern match
  never 1.0

Every `code_refs` entry is resolved against the working directory; one that
does not exist is discarded along with the confidence it was supporting. Cite
paths you have actually read.
