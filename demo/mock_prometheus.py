#!/usr/bin/env python3
"""A Prometheus stand-in serving the demo scenario. No Docker, no backfill.

Answers /api/v1/query_range for the metrics in scenario.py, so different
queries return genuinely different series — a mock that returns the same shape
whatever you ask is worse than none, because the agent will notice and (quite
rightly) refuse to conclude anything.

    python3 demo/mock_prometheus.py            # listens on :9090
"""

from __future__ import annotations

import json
import re
import sys
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))
import scenarios

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 9090


def series_for(query: str, start: float, end: float, step: float) -> list[dict]:
    """Every metric the query names, sampled across the range."""
    named = [m for m in scenarios.METRICS if re.search(rf"\b{m}\b", query)]
    out = []
    for metric in named:
        points = []
        at = start
        while at <= end:
            when = datetime.fromtimestamp(at, UTC)
            points.append([at, str(scenarios.value_at(metric, when))])
            at += step
        out.append({"metric": {"__name__": metric, "job": scenarios.METRICS[metric]}, "values": points})
    return out


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        url = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(url.query).items()}

        if url.path.startswith("/api/v1/query") and not url.path.startswith("/api/v1/query_range"):
            # The reachability check faultbot makes before investigating.
            return self._send({"status": "success", "data": {"resultType": "vector", "result": []}})

        if not url.path.startswith("/api/v1/query_range"):
            return self._send({"status": "error", "error": f"unsupported path {url.path}"})

        step = 60.0
        if q.get("step", "").endswith("m"):
            step = float(q["step"][:-1]) * 60
        elif q.get("step", "").rstrip("s").isdigit():
            step = float(q["step"].rstrip("s"))

        result = series_for(q.get("query", ""), float(q["start"]), float(q["end"]), step)
        self._send({"status": "success", "data": {"resultType": "matrix", "result": result}})

    def _send(self, body: dict) -> None:
        raw = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, fmt, *args) -> None:
        print(f"  prom  {fmt % args}", file=sys.stderr)


if __name__ == "__main__":
    print(f"mock prometheus on :{PORT}")
    for one in scenarios.ALL:
        print(f"{one.__name__.rpartition('.')[2]}: alert at {one.ALERT.isoformat()}")
    print(f"metrics: {', '.join(scenarios.METRICS)}")
    HTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
