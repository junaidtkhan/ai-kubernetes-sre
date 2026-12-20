from datetime import datetime, timezone
from types import SimpleNamespace

from agent.tools import summarize_events


def make_event(type, reason, name, message, minute, count=1, event_time=False):
    time = datetime(2026, 12, 20, 18, minute, tzinfo=timezone.utc)

    return SimpleNamespace(
        type=type,
        reason=reason,
        message=message,
        count=None if event_time else count,
        involved_object=SimpleNamespace(kind="Pod", name=name),
        first_timestamp=None if event_time else time,
        last_timestamp=None if event_time else time,
        event_time=time if event_time else None,
    )


def test_groups_routine_events_by_reason():
    result = summarize_events(
        [
            make_event("Normal", "Started", "new", "Started new", 9, count=3),
            make_event("Normal", "Started", "old", "Started old", 5),
        ]
    )

    assert result == [
        {
            "type": "Normal",
            "reason": "Started",
            "count": 4,
            "first_seen": "2026-12-20T18:05:00Z",
            "last_seen": "2026-12-20T18:09:00Z",
            "object": "Pod/new",
            "message": "Started new",
        }
    ]


def test_keeps_every_distinct_warning():
    result = summarize_events(
        [
            make_event("Warning", "Unhealthy", "a", "refused", 1),
            make_event("Warning", "Unhealthy", "b", "refused", 2),
            make_event("Warning", "Unhealthy", "b", "timeout", 3),
            make_event("Warning", "Unhealthy", "b", "timeout", 4),
        ]
    )

    assert [(e["object"], e["message"], e["count"]) for e in result] == [
        ("Pod/b", "timeout", 2),
        ("Pod/b", "refused", 1),
        ("Pod/a", "refused", 1),
    ]


def test_lists_warnings_before_newer_routine_events():
    result = summarize_events(
        [
            make_event("Normal", "Started", "a", "Started", 9),
            make_event("Warning", "BackOff", "a", "Back-off", 1),
        ]
    )

    assert [e["reason"] for e in result] == ["BackOff", "Started"]


def test_handles_events_that_only_have_event_time():
    [event] = summarize_events(
        [make_event("Normal", "Scheduled", "a", "Assigned", 7, event_time=True)]
    )

    assert event["count"] == 1
    assert event["first_seen"] == event["last_seen"] == "2026-12-20T18:07:00Z"


def test_handles_missing_times():
    event = make_event("Warning", "Odd", "a", "No time", 1)
    event.first_timestamp = event.last_timestamp = None

    [result] = summarize_events([event])

    assert result["first_seen"] is None
    assert result["last_seen"] is None
