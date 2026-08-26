"""Importing faultbot needs a service catalog, read from the working directory.

Credentials are no longer part of that: `faultbot.config` reads the environment
lazily, so a test that does not start a Slack connection needs no tokens. What
remains is `services.toml`, which `faultbot.services` still loads at import
relative to the cwd — so the chdir has to happen before any test module does.
"""

import os
import pathlib
import sys

os.chdir(pathlib.Path(__file__).resolve().parent.parent)
sys.path.insert(0, "demo")
