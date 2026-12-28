import json

import pytest

from agent import remediate
from tests.deployments import (
    FakeApps,
    make_deployment,
    make_replica_set,
    make_template,
)


def make_incident(**options):
    """Revision 2 broke the database hostname."""
    good = make_template({"DB_HOST": "postgres"})
    bad = make_template({"DB_HOST": "wrong-host"})

    return FakeApps(
        make_deployment(bad, available=0),
        [make_replica_set(2, bad), make_replica_set(1, good)],
        **options,
    )


@pytest.fixture(autouse=True)
def no_waiting(monkeypatch):
    monkeypatch.setattr(remediate, "STABLE_SECONDS", 0)
    monkeypatch.setattr(remediate, "ROLLOUT_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr(remediate, "POLL_SECONDS", 0.01)


def answer(monkeypatch, text, terminal=True):
    monkeypatch.setattr("sys.stdin.isatty", lambda: terminal, raising=False)
    monkeypatch.setattr("builtins.input", lambda prompt: text)


def run(apps, audit, revision=None):
    return remediate.remediate(apps, "test-cluster", "web", "demo", revision, audit)


def results(audit):
    return [json.loads(line)["result"] for line in audit.read_text().splitlines()]


def test_approved_rollback_restores_the_previous_settings(monkeypatch, tmp_path, capsys):
    apps, audit = make_incident(), tmp_path / "audit.jsonl"
    answer(monkeypatch, "web")

    assert run(apps, audit) is True

    # The exact change was shown before approval.
    output = capsys.readouterr().out
    assert "now:   wrong-host" in output
    assert "after: postgres" in output
    assert "test-cluster" in output

    [patch] = apps.patches
    guard, change = patch["body"]
    assert guard == {"op": "test", "path": "/metadata/generation", "value": 7}
    [container] = change["value"]["spec"]["containers"]
    assert container["env"] == [{"name": "DB_HOST", "value": "postgres"}]
    assert "pod-template-hash" not in change["value"]["metadata"]["labels"]
    assert results(audit) == ["approved", "stable"]


@pytest.mark.parametrize("text", ["", "y", "yes", "WEB"])
def test_anything_else_cancels(monkeypatch, tmp_path, text):
    apps, audit = make_incident(), tmp_path / "audit.jsonl"
    answer(monkeypatch, text)

    assert run(apps, audit) is False
    assert apps.patches == []
    assert not audit.exists()


def test_a_script_cannot_approve(monkeypatch, tmp_path):
    apps = make_incident()
    answer(monkeypatch, "web", terminal=False)

    with pytest.raises(remediate.RemediationError, match="interactive terminal"):
        run(apps, tmp_path / "audit.jsonl")

    assert apps.patches == []


def test_nothing_changes_if_the_audit_log_cannot_be_written(monkeypatch, tmp_path):
    apps = make_incident()
    answer(monkeypatch, "web")

    with pytest.raises(OSError):
        run(apps, tmp_path / "missing-directory" / "audit.jsonl")

    assert apps.patches == []


def test_reports_a_rollback_that_did_not_recover(monkeypatch, tmp_path):
    apps, audit = make_incident(recovers=False), tmp_path / "audit.jsonl"
    answer(monkeypatch, "web")

    with pytest.raises(remediate.RemediationError, match="did not become stable"):
        run(apps, audit)

    assert len(apps.patches) == 1
    assert results(audit) == ["approved", "not stable"]


def test_warns_when_the_deployment_is_healthy(monkeypatch, tmp_path, capsys):
    apps = make_incident()
    apps.deployment.status.available_replicas = 1
    answer(monkeypatch, "")

    run(apps, tmp_path / "audit.jsonl")

    assert "All replicas are available now" in capsys.readouterr().out


def test_refuses_without_a_usable_target(tmp_path):
    apps = make_incident()

    with pytest.raises(remediate.RemediationError, match="Available: 1"):
        run(apps, tmp_path / "audit.jsonl", revision=5)

    apps.replica_sets = apps.replica_sets[:1]

    with pytest.raises(remediate.RemediationError, match="no earlier revision"):
        run(apps, tmp_path / "audit.jsonl")
