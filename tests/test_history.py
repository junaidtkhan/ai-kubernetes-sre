from datetime import timedelta

from kubernetes import client

from agent.history import compare, get_revisions, summarize_history
from tests.deployments import (
    TIME,
    FakeApps,
    make_deployment,
    make_replica_set,
    make_template,
)


def test_shows_what_each_revision_changed():
    old = make_template({"TIMEOUT_MS": "1000", "MODE": "live"})
    new = make_template({"TIMEOUT_MS": "20", "MODE": "live"}, image="app:2")
    deployment = make_deployment(new)
    apps = FakeApps(
        deployment,
        [
            make_replica_set(9, old),
            make_replica_set(10, new),
            make_replica_set(3, old, owner="another-deployment"),
        ],
    )

    result = summarize_history(deployment, get_revisions(apps, deployment))

    # Sorted as numbers: as text, "9" would come after "10".
    assert [item["revision"] for item in result["revisions"]] == [10, 9]
    assert result["revisions"][0]["changes_from_previous"] == [
        {"field": "containers.app.env.TIMEOUT_MS", "before": "1000", "after": "20"},
        {"field": "containers.app.image", "before": "app:1", "after": "app:2"},
    ]
    assert result["revisions"][1]["changes_from_previous"] is None


def test_a_restart_is_not_a_configuration_change():
    restarted = {"kubectl.kubernetes.io/restartedAt": "2026-12-28T10:00:00Z"}

    assert compare(make_template({"A": "1"}), make_template({"A": "1"}, **restarted)) == []


def test_a_changed_password_is_listed_but_not_shown():
    [change] = compare(
        make_template({"DB_PASSWORD": "old-secret"}),
        make_template({"DB_PASSWORD": "new-secret"}),
    )

    assert change["field"] == "containers.app.env.DB_PASSWORD"
    assert (change["before"], change["after"]) == ("***", "***")


def test_added_and_removed_settings_have_no_other_side():
    changes = compare(make_template({"OLD": "1"}), make_template({"NEW": "2"}))

    assert changes == [
        {"field": "containers.app.env.NEW", "before": None, "after": "2"},
        {"field": "containers.app.env.OLD", "before": "1", "after": None},
    ]


def test_a_reused_revision_does_not_report_a_misleading_time():
    template = make_template({})
    replica_set = make_replica_set(5, template, earlier="1,3")

    [revision] = summarize_history(make_deployment(template), [replica_set])["revisions"]

    assert revision["created_at"] is None
    assert revision["same_as_earlier_revision"] == "1,3"


def test_shows_the_harmful_change_after_returning_to_an_earlier_revision():
    # Revisions 1 (image app:1), 2 (good), 3 (broken), then back to 2 as 4.
    first = make_replica_set(1, make_template({"HOST": "postgres"}))
    good = make_replica_set(4, make_template({"HOST": "postgres"}, "app:2"), earlier="2")
    broken = make_replica_set(3, make_template({"HOST": "wrong-host"}, "app:2"))

    revisions = summarize_history(
        make_deployment(good.spec.template), [good, broken, first]
    )["revisions"]

    host = "containers.app.env.HOST"
    assert [(r["revision"], r["changes_from_previous"]) for r in revisions] == [
        (4, [{"field": host, "before": "wrong-host", "after": "postgres"}]),
        (3, [{"field": host, "before": "postgres", "after": "wrong-host"}]),
        (1, None),
    ]


def test_last_change_ignores_the_controller_and_scaling():
    def edit(manager, minutes, subresource=None):
        return client.V1ManagedFieldsEntry(
            manager=manager,
            time=TIME + timedelta(minutes=minutes),
            subresource=subresource,
        )

    deployment = make_deployment(make_template({}))
    deployment.metadata.managed_fields = [
        edit("helm", 0),
        edit("kubectl-edit", 5),
        edit("autoscaler", 7, subresource="scale"),
        edit("kube-controller-manager", 9),
    ]

    assert summarize_history(deployment, [])["last_change"] == {
        "at": "2026-12-28T10:05:00Z",
        "by": "kubectl-edit",
    }
