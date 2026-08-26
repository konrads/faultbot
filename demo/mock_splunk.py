#!/usr/bin/env python3
"""A Splunk stand-in serving the demo incidents over the export endpoint.

Honouring the time window is the whole point: the `logs` tool asks for the
incident window AND the same clock window 1 and 7 days back, and scores a
signature by the difference. A mock that returned the same lines for every
window would make everything look novel and prove nothing — so the baseline
windows here get routine traffic only.

    python3 demo/mock_splunk.py            # listens on :8089 over TLS

Self-signed, so run the bot with SPLUNK_VERIFY_SSL=0.
"""

from __future__ import annotations

import json
import random
import re
import ssl
import subprocess
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs

sys.path.insert(0, str(Path(__file__).resolve().parent))
import scenarios

PORT = int(sys.argv[1]) if len(sys.argv) > 1 else 8089
PER_MINUTE = 6
SLOTS_PER_SECOND = 2.5  # solana, near enough for a fixture


def certificate() -> str:
    """A throwaway self-signed cert, so the client's https:// works."""
    path = Path(tempfile.gettempdir()) / "mock-splunk.pem"
    if not path.exists():
        subprocess.run(
            f"openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=localhost -keyout {path} -out {path}".split(),
            check=True,
            capture_output=True,
        )
    return str(path)


def rows(sourcetype: str, earliest: datetime, latest: datetime) -> list[dict]:
    """Log lines for a window. Only an incident window carries the novel
    errors; every other window is routine traffic, and so is the baseline."""
    if sourcetype not in scenarios.SOURCETYPES:
        return []

    out = []
    at = earliest.replace(second=0, microsecond=0)
    while at <= latest:
        routine, novel = scenarios.templates(sourcetype, at)
        pool = routine + novel * 3
        for _ in range(PER_MINUTE):
            level, template = random.choice(pool)
            # Lag grows with the incident and slots follow it at the chain's
            # slot rate, so no two lines contradict each other.
            lag = scenarios.since_onset(sourcetype, at)
            out.append(
                {
                    "_time": at.isoformat(),
                    "level": level,
                    "message": template.format(
                        n=random.randint(300000, 400000),
                        n2=random.randint(1, 64),
                        ms=random.randint(5, 90),
                        lag=lag,
                        slots=int(lag * SLOTS_PER_SECOND),
                    ),
                    "host": "demo",
                }
            )
        at += timedelta(minutes=1)
    return out


def when(value: str) -> datetime:
    # Form decoding turns the `+` of a UTC offset into a space; put it back.
    value = re.sub(r" (\d{2}:?\d{2})$", r"+\1", value.strip())
    return datetime.fromisoformat(value).astimezone(UTC)


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        """Answer the reachability check faultbot makes before investigating."""
        self._send(b'{"generator": {"build": "mock"}}')

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length", 0))
        form = {k: v[0] for k, v in parse_qs(self.rfile.read(length).decode()).items()}

        spl = form.get("search", "")
        match = re.search(r"sourcetype=(\S+)", spl)
        found = rows(match.group(1) if match else "", when(form["earliest_time"]), when(form["latest_time"]))

        self._send("".join(json.dumps({"result": r}) + "\n" for r in found).encode())

    def _send(self, raw: bytes) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, fmt, *args) -> None:
        print(f"  splunk  {fmt % args}", file=sys.stderr)


if __name__ == "__main__":
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(certificate())
    server = HTTPServer(("127.0.0.1", PORT), Handler)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    print(f"mock splunk on :{PORT} (TLS, self-signed)")
    print("run the bot with SPLUNK_VERIFY_SSL=0")
    for one in scenarios.ALL:
        print(f"{one.__name__.rpartition('.')[2]}: alert at {one.ALERT.isoformat()}")
    print(f"sourcetypes: {', '.join(scenarios.SOURCETYPES)}")
    server.serve_forever()
