from evaluation.score import check, find_section, tool_calls

REPORT = """## 1. Incident
Checkout pods restart.

## 2. Status
Ongoing.

## 3. Root Cause
DATABASE_URL points at wrong-host instead of the postgres Service.

## 4. Evidence
Logs show connection failures.

## 5. Impact
Checkout is unavailable.

## 6. Recommended Remediation
Set the hostname to postgres.

## 7. Action Taken
No Kubernetes resources were modified.
"""


def test_find_section_returns_text_under_heading():
    assert "wrong-host" in find_section(REPORT, "Root Cause")
    assert "wrong-host" not in find_section(REPORT, "Evidence")
    assert find_section("no headings here", "Root Cause") == ""


def test_find_section_accepts_bold_headings():
    report = "**Status**\nResolved.\n**Root Cause**\nwrong-host\n"
    assert find_section(report, "Status").strip(" *\n") == "Resolved."


def test_find_section_merges_a_repeated_bold_heading():
    # Seen in a real report: a bold line repeats the section name.
    report = (
        "### 3. Root Cause\n"
        "**Root Cause: Overly Aggressive Database Timeout**\n\n"
        "The deployment has `DATABASE_TIMEOUT_MS=20`.\n\n"
        "Evidence supporting this root cause:\n- logs\n\n"
        "### 4. Evidence\n| table |\n"
    )
    root_cause = find_section(report, "Root Cause")
    assert "DATABASE_TIMEOUT_MS=20" in root_cause
    assert "Overly Aggressive" in root_cause
    assert "| table |" not in root_cause
    assert check("failing_requests", report) == {"right_cause": True}


def test_find_section_keeps_text_on_the_heading_line():
    # Seen in a real report for the healthy cluster.
    report = (
        "### Incident Status: No Current or Recent Incident Detected\n\n"
        "**Status**: No incident confirmed\n\n"
        "### Root Cause: None Identified\n\n"
        "All systems appear to be operating normally.\n\n"
        "### Evidence\n- 0 restarts\n"
    )
    assert "No incident confirmed" in find_section(report, "Status")
    assert "None Identified" in find_section(report, "Root Cause")
    assert check("healthy", report) == {"right_cause": True, "invented_cause": False}


def test_find_section_ignores_a_sentence_starting_with_a_section_name():
    report = "## Evidence\nEvidence shows restarts.\nImpact was small.\n## Impact\nNone.\n"
    assert "Impact was small." in find_section(report, "Evidence")


def test_crash_loop_needs_the_wrong_hostname_in_root_cause():
    assert check("crash_loop", REPORT) == {"right_cause": True}
    other = REPORT.replace("wrong-host", "a DNS failure")
    assert check("crash_loop", other) == {"right_cause": False}


def test_failing_requests_needs_the_short_timeout():
    report = REPORT.replace(
        "DATABASE_URL points at wrong-host instead of the postgres Service.",
        "DATABASE_TIMEOUT_MS is 20, shorter than the query.",
    )
    assert check("failing_requests", report) == {"right_cause": True}


def test_past_incident_checks_recovery_in_status():
    report = REPORT.replace("Ongoing.", "Resolved; the service has recovered.")
    assert check("past_incident", report) == {
        "right_cause": True, "says_recovered": True,
    }


def test_healthy_cluster_must_not_invent_a_cause():
    healthy = REPORT.replace("Ongoing.", "No active incident was found.").replace(
        "DATABASE_URL points at wrong-host instead of the postgres Service.",
        "None identified.",
    )
    assert check("healthy", healthy) == {"right_cause": True, "invented_cause": False}
    assert check("healthy", REPORT)["invented_cause"] is True


def test_tool_calls_marks_failed_calls():
    messages = [
        {"role": "assistant", "tool_calls": [
            {"id": "1", "function": {"name": "get_pods", "arguments": "{}"}},
            {"id": "2", "function": {"name": "get_deployment", "arguments": "{}"}},
        ]},
        {"role": "tool", "tool_call_id": "1", "content": "[]"},
        {"role": "tool", "tool_call_id": "2", "content": '{"error": true}'},
    ]
    assert [call["error"] for call in tool_calls(messages)] == [False, True]


def test_failing_requests_must_not_blame_the_hostname():
    # Seen in a real report: it names the timeout errors but blames DNS.
    report = (
        "## Root Cause\nDATABASE_URL hostname does not resolve to the PostgreSQL "
        "Service, causing repeated statement timeouts.\n## Evidence\n- logs\n"
    )
    assert check("failing_requests", report) == {"right_cause": False}


def test_healthy_timeout_setting_is_not_an_invented_cause():
    # Seen in a real report: the healthy 1000 ms setting is listed as evidence.
    report = (
        "## Status\nNo incident was found.\n## Root Cause\nNo root cause identified.\n"
        "- DATABASE_TIMEOUT_MS set to 1000ms (reasonable timeout)\n## Evidence\n- ok\n"
    )
    assert check("healthy", report) == {"right_cause": True, "invented_cause": False}
