"""Record a real incident for the website, from failure to recovery.

It breaks the demo service, lets the agent investigate, rolls the change back,
and saves what happened with the real times. Needs the demo cluster and the
local model.

Usage:
    python -m website.record crash_loop
"""

import asyncio
import json
import os
import pty
import subprocess
import sys
import tempfile
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

from agent import agent
from agent.query_api import get_query_result
from agent.redact import redact
from evaluation.run import ROOT, PortForwards, kubectl, reset_cluster

INCIDENTS = {
    "crash_loop": "kubernetes/broken-checkout.yaml",
    "failing_requests": "kubernetes/failing-checkout.yaml",
}
QUESTION = (
    "Users report that checkout fails. Investigate the demo namespace and find "
    "out whether there is a current or recent incident. If there is, identify "
    "the root cause using the available evidence. If there is none, say so."
)

BASELINE_SECONDS = 60
SECONDS_BEFORE_INVESTIGATION = 90
SECONDS_AFTER_RECOVERY = 60
SAMPLE_SECONDS = 2


def pod_status(pod: dict) -> str:
    """The STATUS column of "kubectl get pods"."""
    if "deletionTimestamp" in pod["metadata"]:
        return "Terminating"
    for container in pod["status"].get("containerStatuses", []):
        state = container["state"]
        if "waiting" in state:
            return state["waiting"].get("reason", "Waiting")
        if "terminated" in state:
            return state["terminated"].get("reason", "Terminated")
    return pod["status"]["phase"]


class Recorder(threading.Thread):
    """Save the list of pods each time it changes."""

    def __init__(self):
        super().__init__(daemon=True)
        self.samples = []
        self.finished = threading.Event()

    def run(self) -> None:
        while not self.finished.is_set():
            pods = [
                {
                    "name": pod["metadata"]["name"],
                    "app": pod["metadata"]["labels"].get("app"),
                    "status": pod_status(pod),
                    "ready": all(
                        container["ready"]
                        for container in pod["status"].get("containerStatuses", [])
                    ),
                    "restarts": sum(
                        container["restartCount"]
                        for container in pod["status"].get("containerStatuses", [])
                    ),
                }
                for pod in json.loads(kubectl("-n", "demo", "get", "pods", "-o", "json"))[
                    "items"
                ]
            ]
            if not self.samples or self.samples[-1]["pods"] != pods:
                self.samples.append({"time": time.time(), "pods": pods})
            self.finished.wait(SAMPLE_SECONDS)


def investigate() -> dict:
    record = {}
    calls = []

    def on_tool_call(name: str, arguments: dict) -> None:
        print(f"  {name}({arguments})", flush=True)
        calls.append({"time": time.time(), "tool": name, "arguments": arguments})

    started = time.time()
    report = asyncio.run(agent.investigate(QUESTION, record, on_tool_call))
    results = [
        message["content"] for message in record["messages"] if message["role"] == "tool"
    ]
    # Every call is recorded unless the model asked for a tool that does not exist.
    assert len(results) == len(calls), "a tool call was rejected; record again"

    return {
        "question": QUESTION,
        "started": started,
        "finished": time.time(),
        "requests": record["requests"],
        "steps": [{**call, "result": result} for call, result in zip(calls, results)],
        "report": report,
    }


def approve_rollback() -> dict:
    """Run the real command in a terminal and type the approval."""
    with tempfile.TemporaryDirectory() as directory:
        audit = Path(directory) / "audit.jsonl"
        started = time.time()
        process, terminal = pty.fork()

        if process == 0:
            # The agent's kubeconfig is in KUBECONFIG and may not do this.
            os.environ.pop("KUBECONFIG", None)
            os.execv(sys.executable, [
                sys.executable, "-m", "agent.remediate", "checkout-service",
                "--context", "kind-ai-sre", "--audit-log", str(audit),
            ])

        output = b""
        answered = False
        while True:
            try:
                chunk = os.read(terminal, 1024)
            except OSError:
                break
            if not chunk:
                break
            output += chunk
            if not answered and b"to cancel: " in output:
                os.write(terminal, b"checkout-service\n")
                answered = True

        _, status = os.waitpid(process, 0)
        if os.waitstatus_to_exitcode(status) != 0:
            raise RuntimeError(f"The rollback failed:\n{output.decode()}")

        return {
            "started": started,
            "finished": time.time(),
            "output": output.decode().replace("\r\n", "\n"),
            # Not the whole audit entry: it names the person who approved.
            "changes": json.loads(audit.read_text().splitlines()[0])["changes"],
        }


def read_logs(started: float, finished: float) -> list:
    """Return every demo log line of the recording from Loki, oldest first."""
    streams = get_query_result("Loki", "http://localhost:3100", "/loki/api/v1/query_range", {
        "query": '{namespace="demo", container!="postgres"}',
        "start": int(started * 1e9),
        "end": int(finished * 1e9),
        "direction": "forward",
        "limit": 5000,
    })
    return sorted(
        [int(timestamp) / 1e9, stream["stream"]["pod"], redact(line)]
        for stream in streams
        for timestamp, line in stream["values"]
    )


def record(incident: str) -> dict:
    with tempfile.TemporaryDirectory() as directory:
        forwards = PortForwards(Path(directory))
        try:
            print("Resetting the cluster", flush=True)
            reset_cluster(forwards)
            recorder = Recorder()
            started = time.time()
            recorder.start()
            time.sleep(BASELINE_SECONDS)

            print("Breaking the service", flush=True)
            broken = time.time()
            kubectl("apply", "-f", str(ROOT / INCIDENTS[incident]))
            time.sleep(SECONDS_BEFORE_INVESTIGATION)

            print("Investigating", flush=True)
            investigation = investigate()
            print("Rolling back", flush=True)
            rollback = approve_rollback()
            time.sleep(SECONDS_AFTER_RECOVERY)

            recorder.finished.set()
            recorder.join()
            finished = time.time()
            logs = read_logs(started, finished)
        finally:
            forwards.stop()
            kubectl("apply", "-f", str(ROOT / "kubernetes/checkout.yaml"))

    return {
        "incident": incident,
        "recorded_at": datetime.fromtimestamp(started, timezone.utc).isoformat(),
        "model": "qwen3.5:4b",
        "started": started,
        "broken": broken,
        "finished": finished,
        "pods": recorder.samples,
        "logs": logs,
        "investigation": investigation,
        "rollback": rollback,
    }


if __name__ == "__main__":
    name = sys.argv[1]
    data = record(name)
    path = Path(__file__).parent / "data" / f"{name}.json"
    path.write_text(json.dumps(data, separators=(",", ":")))
    print(f"Saved {path}")
