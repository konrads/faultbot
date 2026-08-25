"""Importing faultbot needs a Slack token and a service catalog.

Both are read at import time, so they are set before any test module loads.
Removing that requirement is a refactor in its own right; until then this is
what makes the package importable in isolation.
"""

import os
import pathlib
import sys

os.environ.setdefault("SLACK_BOT_TOKEN", "xoxb-test")
os.chdir(pathlib.Path(__file__).resolve().parent.parent)
sys.path.insert(0, "demo")
