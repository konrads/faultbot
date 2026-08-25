"""The catalog decides what gets staged and swept."""

import pytest

from faultbot.services import SERVICES, Deployment, Service, fanout, mentioned, repo_name, repos


@pytest.fixture(autouse=True)
def catalog():
    """A known graph: ingestor -> gateway -> node, and an unrelated service."""
    original = dict(SERVICES)
    SERVICES.clear()
    SERVICES.update(
        {
            "block-ingestor": Service(name="block-ingestor", repo="git@h:acme/bi.git", depends_on=["rpc-gateway"]),
            "rpc-gateway": Service(name="rpc-gateway", repo="git@h:acme/gw.git", depends_on=["solana-node"]),
            "solana-node": Service(name="solana-node"),
            "kafka": Service(name="kafka", repo="git@h:acme/kafka.git"),
        }
    )
    yield
    SERVICES.clear()
    SERVICES.update(original)


def test_the_walk_is_breadth_first_and_bounded():
    assert fanout("block-ingestor", depth=2) == ["block-ingestor", "rpc-gateway", "solana-node"]
    assert fanout("block-ingestor", depth=1) == ["block-ingestor", "rpc-gateway"]


def test_an_unknown_root_walks_nowhere():
    assert fanout("nope") == []


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("git@github.com:acme/rpc-gateway.git", "rpc-gateway"),
        ("https://gitlab.com/group/sub/api.git", "api"),
        ("git@host:api.git", "api"),  # ssh url with no owner segment
    ],
)
def test_repo_name(url, expected):
    assert repo_name(url) == expected


def test_the_longest_matching_name_wins():
    SERVICES["parser"] = Service(name="parser")
    SERVICES["solana-parser"] = Service(name="solana-parser")
    assert mentioned("solana-parser is unhappy") == "solana-parser"


def test_an_unrecognised_alert_names_nothing():
    assert mentioned("everything is on fire") is None


def test_a_deployed_service_is_staged_at_its_commit():
    deployed = {"rpc-gateway": Deployment("rpc-gateway", "git@h:acme/gw.git", "abc123")}
    assert repos("rpc-gateway", deployed) == {"git@h:acme/gw.git": "abc123"}


def test_a_service_with_no_record_falls_back_to_the_branch_tip():
    assert repos("block-ingestor", {}, depth=1) == {"git@h:acme/bi.git": "", "git@h:acme/gw.git": ""}


def test_an_unrecognised_alert_stages_everything():
    assert len(repos(None, {})) == 3  # solana-node has no repo
