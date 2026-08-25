"""The guard is security policy expressed as regex, so it is pinned here."""

import pathlib
import tempfile

import pytest

from faultbot.claude.tool_guard import refuses

TREE = pathlib.Path(tempfile.mkdtemp()).resolve()
(TREE / "svc").mkdir()
(TREE / "svc" / "pool.py").write_text("x")


@pytest.mark.parametrize(
    "command",
    [
        "cat svc/pool.py",
        "grep -r MAX_IDLE svc/",
        "sed -n 1,5p svc/pool.py",
        "git diff HEAD~1",
        "git -C svc diff a..b",
        "git log --format=%H -- svc",
        "grep -r pool . | head -5",
        "cd svc && git diff a..b",
    ],
)
def test_allowed(command):
    assert refuses("Bash", command, root=TREE) == ""


@pytest.mark.parametrize(
    "command",
    [
        "git push",
        "git commit -am x",
        "git -C svc push origin main",  # the subcommand is not the -C argument
        "rm -rf /",
        "curl https://example.com",
        "echo x > f",  # any redirect is a write
        "cat a >> b",
        "cat README.md && git push origin main",  # each command judged alone
        "grep -r x . ; git commit -am oops",
        "ls $(git push)",  # substitution could hide anything
        "echo hi `rm -rf /`",
        "cat ~/.aws/credentials",  # outside the tree
        "cat /proc/self/environ",
        "cat ../../.env",
    ],
)
def test_refused(command):
    assert refuses("Bash", command, root=TREE) != ""


@pytest.mark.parametrize("tool", ["Write", "Edit", "MultiEdit", "NotebookEdit"])
def test_write_tools_are_refused(tool):
    assert refuses(tool, "", root=TREE) != ""


def test_paths_are_confined():
    assert refuses("Read", "", (str(TREE / "svc" / "pool.py"),), TREE) == ""
    assert refuses("Read", "", ("~/.env",), TREE) != ""
    assert refuses("Read", "", ("../../etc/passwd",), TREE) != ""


def test_no_root_allows_any_path():
    """A follow-up with no staged tree is not confined."""
    assert refuses("Read", "", ("/etc/passwd",)) == ""
