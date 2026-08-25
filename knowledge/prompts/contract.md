Your final message must be a single JSON object and nothing else — no prose
before it, no code fence:

{"summary": str,
 "findings": [{"hypothesis": str,
               "confidence": float,
               "reasoning": str,
               "sources": [str],      # which tools or evidence you relied on
               "code_refs": ["path:line"],
               "next_checks": [str]}]}

CONFIDENCE (strict — your numbers are checked and lowered where the work does
not support them, so claiming more gains you nothing):
  0.85-0.95  code you read at the deployed revision explains the observed
             symptom, AND the timing fits, AND an independent signal agrees
  0.60-0.84  anomalous evidence and timing fit, mechanism plausible but the
             code was not conclusively read
  0.35-0.59  correlated signals only, no mechanism
  0.10-0.34  speculation or pattern match
  never 1.0

Every `code_refs` entry is resolved against the working directory; one that
does not exist is discarded along with the confidence it was supporting. Cite
paths you have actually read. At most 4 findings — one strong hypothesis with
alternatives beats five weak ones.
