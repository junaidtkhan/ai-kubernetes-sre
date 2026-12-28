"""Run every scenario several times and save one result file per run.

The scenarios are set up with the administrator kubeconfig. The agent itself
still uses its read-only kubeconfig from .env.

Before each run, the demo namespace is reset and Prometheus, Loki and Fluent
Bit are restarted with empty storage, so evidence from one run cannot leak
into the next.

Usage:
    python -m evaluation.run --rounds 10 --out evaluation/results/baseline

Runs that already have a result file are skipped, so an interrupted
evaluation can be resumed with the same command. Create a file named STOP in
the output directory to stop after the current run.
"""

import argparse
import asyncio
import json
import os
import re
import subprocess
import threading
import time
import traceback
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

from agent import agent  # noqa: E402  (needs the environment loaded first)
from evaluation.scenarios import HEALTHY, QUESTION, SCENARIOS  # noqa: E402

ADMIN_KUBECONFIG = os.path.expanduser(
    os.getenv("EVAL_ADMIN_KUBECONFIG", "~/.kube/config")
)
ADMIN_CONTEXT = os.getenv("EVAL_ADMIN_CONTEXT", "kind-ai-sre")

WARMUP_SECONDS = 180
MAX_CONSECUTIVE_ERRORS = 3

PORT_FORWARDS = {
    "prometheus": ("monitoring", "svc/prometheus", 9090, "/-/ready"),
    "loki": ("logging", "svc/loki", 3100, "/ready"),
}


def log(message: str) -> None:
    print(f"{datetime.now().strftime('%H:%M:%S')} {message}", flush=True)


def kubectl(*args: str, timeout: int = 300) -> str:
    # Pass the kubeconfig explicitly: .env points KUBECONFIG at the agent's
    # read-only config, which cannot set up scenarios.
    command = [
        "kubectl", "--kubeconfig", ADMIN_KUBECONFIG, "--context", ADMIN_CONTEXT,
        *args,
    ]
    result = subprocess.run(
        command, capture_output=True, text=True, timeout=timeout,
    )
    if result.returncode != 0:
        raise RuntimeError(
            f"kubectl {' '.join(args)} failed: {result.stderr.strip()}"
        )
    return result.stdout


def wait_for_pods(namespace: str, selector: str | None = None, timeout: int = 240) -> None:
    """Wait until every pod is Ready and no pod is still terminating."""
    deadline = time.monotonic() + timeout
    args = ["-n", namespace, "get", "pods", "-o", "json"]
    if selector:
        args += ["-l", selector]

    while time.monotonic() < deadline:
        pods = json.loads(kubectl(*args))["items"]
        settled = pods and all(
            "deletionTimestamp" not in pod["metadata"]
            and any(
                condition["type"] == "Ready" and condition["status"] == "True"
                for condition in pod.get("status", {}).get("conditions", [])
            )
            for pod in pods
        )
        if settled:
            return
        time.sleep(3)

    raise RuntimeError(f"Pods in {namespace} ({selector}) did not become ready")


def wait_for_no_pods(namespace: str, selector: str, timeout: int = 120) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        pods = json.loads(
            kubectl("-n", namespace, "get", "pods", "-l", selector, "-o", "json")
        )["items"]
        if not pods:
            return
        time.sleep(2)
    raise RuntimeError(f"Pods in {namespace} ({selector}) did not stop")


ERROR_WORDS = re.compile(r"fail|error|exception|traceback|refused", re.I)


def check_clean_logs() -> None:
    """Fail if the healthy demo pods have logged an error since the reset."""
    for deployment in ("checkout-service", "checkout-traffic"):
        logs = kubectl("-n", "demo", "logs", f"deployment/{deployment}")
        if ERROR_WORDS.search(logs):
            raise RuntimeError(f"Healthy {deployment} logged an error:\n{logs[-3000:]}")


def wait_for_postgres(timeout: int = 120) -> None:
    wait_for_pods("demo", "app=postgres")
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            kubectl(
                "-n", "demo", "exec", "deployment/postgres", "--",
                "pg_isready", "-h", "127.0.0.1", "-U", "postgres", "-d", "orders",
                timeout=20,
            )
            return
        except RuntimeError:
            time.sleep(2)
    raise RuntimeError("Postgres did not accept connections")


class PortForwards:
    def __init__(self, log_dir: Path):
        self.log_dir = log_dir
        self.processes = {}

    def start(self) -> None:
        for name, (namespace, target, port, _) in PORT_FORWARDS.items():
            log_file = open(self.log_dir / f"port-forward-{name}.log", "a")
            self.processes[name] = subprocess.Popen(
                [
                    "kubectl", "--kubeconfig", ADMIN_KUBECONFIG,
                    "--context", ADMIN_CONTEXT, "-n", namespace,
                    "port-forward", "--address", "127.0.0.1", target,
                    f"{port}:{port}",
                ],
                stdout=log_file, stderr=subprocess.STDOUT,
            )
        self.wait_until_ready()

    def stop(self) -> None:
        for process in self.processes.values():
            process.terminate()
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
        self.processes = {}

    def healthy(self) -> bool:
        for name, (_, _, port, path) in PORT_FORWARDS.items():
            process = self.processes.get(name)
            if process is None or process.poll() is not None:
                return False
            try:
                with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}{path}", timeout=5,
                ) as response:
                    if response.status != 200:
                        return False
            except OSError:
                return False
        return True

    def wait_until_ready(self, timeout: int = 120) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.healthy():
                return
            time.sleep(3)
        raise RuntimeError("Prometheus or Loki did not become reachable")


def delete_old_revisions() -> None:
    """Remove earlier Deployment versions, which show previous incidents."""
    replica_sets = json.loads(kubectl("-n", "demo", "get", "replicasets", "-o", "json"))
    old = [
        item["metadata"]["name"]
        for item in replica_sets["items"]
        if item["spec"]["replicas"] == 0
    ]
    if old:
        kubectl("-n", "demo", "delete", "replicasets", *old)


def reset_cluster(forwards: PortForwards) -> None:
    """Return to a healthy demo namespace with no events, metrics or logs."""
    kubectl("apply", "-f", str(ROOT / HEALTHY))

    # Stop the traffic first. Requests cut off by a restart make the healthy
    # pods log errors that the agent would then find.
    kubectl("-n", "demo", "scale", "deployment/checkout-traffic", "--replicas=0")
    wait_for_no_pods("demo", "app=checkout-traffic")

    # New pods start with new log files. Postgres first, because the checkout
    # service connects to it on startup.
    for deployment in ("postgres", "checkout-service"):
        kubectl("-n", "demo", "rollout", "restart", f"deployment/{deployment}")
        kubectl(
            "-n", "demo", "rollout", "status", f"deployment/{deployment}",
            "--timeout=240s", timeout=260,
        )
        if deployment == "postgres":
            # Postgres has no readiness probe, so Ready does not mean it
            # accepts connections. Otherwise the healthy checkout pod logs a
            # connection error.
            wait_for_postgres()
    wait_for_pods("demo")

    kubectl("-n", "demo", "scale", "deployment/checkout-traffic", "--replicas=1")
    kubectl(
        "-n", "demo", "rollout", "status", "deployment/checkout-traffic",
        "--timeout=240s", timeout=260,
    )
    wait_for_pods("demo")

    # Prometheus and Loki keep their data in emptyDir volumes, so replacing
    # the pods empties them. Fluent Bit then reads the new log files again.
    forwards.stop()
    kubectl("-n", "monitoring", "delete", "pod", "-l", "app=prometheus", "--wait=true")
    kubectl("-n", "logging", "delete", "pod", "-l", "app=loki", "--wait=true")
    wait_for_pods("monitoring", "app=prometheus")
    wait_for_pods("logging", "app=loki")
    kubectl("-n", "logging", "delete", "pod", "-l", "app=fluent-bit", "--wait=true")
    wait_for_pods("logging", "app=fluent-bit")

    delete_old_revisions()
    kubectl("-n", "demo", "delete", "events", "--all")
    forwards.start()


def run_steps(steps: list) -> None:
    for kind, value in steps:
        if kind == "apply":
            kubectl("apply", "-f", str(ROOT / value))
        elif kind == "wait":
            time.sleep(value)
        elif kind == "rollout":
            kubectl(
                "-n", "demo", "rollout", "status", f"deployment/{value}",
                "--timeout=240s", timeout=260,
            )
        else:
            raise ValueError(f"Unknown step: {kind}")


EVIDENCE_TEXTS = ("Database connection failed", "wrong-host", "statement timeout")


def count_loki_lines(minutes: int = 30) -> dict:
    """Count the log lines in Loki that show each incident's cause.

    This shows whether the evidence was there to find, so that a wrong report
    can be told apart from missing data.
    """
    counts = {}
    end = time.time_ns()
    for text in EVIDENCE_TEXTS:
        query = urllib.parse.urlencode({
            "query": f'{{namespace="demo"}} |= {json.dumps(text)}',
            "start": end - minutes * 60 * 10**9,
            "end": end,
            "limit": 5000,
        })
        try:
            with urllib.request.urlopen(
                f"http://127.0.0.1:3100/loki/api/v1/query_range?{query}", timeout=10,
            ) as response:
                streams = json.load(response)["data"]["result"]
            counts[text] = sum(len(stream["values"]) for stream in streams)
        except (OSError, ValueError, KeyError) as exc:
            counts[text] = f"unavailable: {exc}"
    return counts


def read_swap_mb() -> float | None:
    output = subprocess.run(
        ["sysctl", "-n", "vm.swapusage"], capture_output=True, text=True,
    ).stdout
    match = re.search(r"used = ([\d.]+)M", output)
    return float(match.group(1)) if match else None


def read_free_percent() -> int | None:
    output = subprocess.run(
        ["memory_pressure", "-Q"], capture_output=True, text=True,
    ).stdout
    match = re.search(r"(\d+)%", output)
    return int(match.group(1)) if match else None


def read_ollama_mb() -> float:
    output = subprocess.run(
        ["ps", "-axo", "rss=,comm="], capture_output=True, text=True,
    ).stdout
    total_kb = 0
    for line in output.splitlines():
        rss, _, command = line.strip().partition(" ")
        if "ollama" in command and rss.isdigit():
            total_kb += int(rss)
    return round(total_kb / 1024, 1)


class MemorySampler(threading.Thread):
    def __init__(self, interval: int = 10):
        super().__init__(daemon=True)
        self.interval = interval
        self.stopped = threading.Event()
        self.samples = []

    def run(self) -> None:
        while not self.stopped.is_set():
            self.samples.append({
                "swap_mb": read_swap_mb(),
                "free_percent": read_free_percent(),
                "ollama_mb": read_ollama_mb(),
            })
            self.stopped.wait(self.interval)

    def summary(self) -> dict:
        def values(key):
            return [s[key] for s in self.samples if s[key] is not None]

        return {
            "swap_mb_start": values("swap_mb")[0] if values("swap_mb") else None,
            "swap_mb_max": max(values("swap_mb"), default=None),
            "free_percent_min": min(values("free_percent"), default=None),
            "ollama_mb_max": max(values("ollama_mb"), default=None),
        }


def run_one(scenario_name: str, forwards: PortForwards) -> dict:
    scenario = SCENARIOS[scenario_name]
    result = {
        "scenario": scenario_name,
        "expected": scenario["expected"],
        "question": QUESTION,
        "model": os.getenv("LLM_MODEL") or agent.DEFAULT_LLM_MODEL,
        "started_at": datetime.now(timezone.utc).isoformat(),
    }

    started = time.monotonic()
    log(f"{scenario_name}: resetting the cluster")
    reset_cluster(forwards)
    log(f"{scenario_name}: warming up for {WARMUP_SECONDS} seconds")
    time.sleep(WARMUP_SECONDS)
    check_clean_logs()
    log(f"{scenario_name}: setting up the scenario")
    run_steps(scenario["steps"])
    result["setup_seconds"] = round(time.monotonic() - started, 1)

    if not forwards.healthy():
        log("Port-forwards stopped working; restarting them")
        forwards.stop()
        forwards.start()

    # What the cluster looked like when the investigation started, for grading.
    result["cluster_at_start"] = kubectl("-n", "demo", "get", "pods,deployments", "-o", "wide")
    result["evidence_in_loki"] = count_loki_lines()

    record = {}
    sampler = MemorySampler()
    sampler.start()
    log(f"{scenario_name}: investigating")
    started = time.monotonic()
    try:
        asyncio.run(agent.investigate(QUESTION, record))
        result["error"] = None
    except Exception:
        result["error"] = traceback.format_exc()
    finally:
        sampler.stopped.set()
        sampler.join()

    result["investigation_seconds"] = round(time.monotonic() - started, 1)
    result["report"] = record.get("report")
    result["draft_report"] = record.get("draft_report")
    result["requests"] = record.get("requests", [])
    result["messages"] = record.get("messages", [])
    result["memory"] = sampler.summary()
    result["finished_at"] = datetime.now(timezone.utc).isoformat()
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--rounds", type=int, default=1)
    parser.add_argument("--out", required=True)
    parser.add_argument(
        "--scenarios", default=",".join(SCENARIOS),
        help="Comma-separated scenario names, run in this order each round.",
    )
    args = parser.parse_args()

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    scenario_names = args.scenarios.split(",")
    for name in scenario_names:
        if name not in SCENARIOS:
            raise SystemExit(f"Unknown scenario: {name}")

    forwards = PortForwards(out)
    consecutive_errors = 0

    try:
        # Run the scenarios in turn, so that a stopped evaluation still has
        # results for each of them.
        for round_number in range(1, args.rounds + 1):
            for name in scenario_names:
                path = out / f"{round_number:02d}-{name}.json"
                if path.exists():
                    continue
                if (out / "STOP").exists():
                    log("STOP file found; stopping")
                    return

                try:
                    result = run_one(name, forwards)
                except Exception:
                    # The cluster could not be set up. Record it and go on.
                    error = traceback.format_exc()
                    log(f"{name}: setup failed\n{error}")
                    (out / f"{round_number:02d}-{name}.setup-error.txt").write_text(error)
                    consecutive_errors += 1
                else:
                    result["round"] = round_number
                    path.write_text(json.dumps(result, indent=2, default=str))
                    status = "error" if result["error"] else "done"
                    log(
                        f"{name}: {status} in {result['investigation_seconds']}s, "
                        f"{len(result['requests'])} model requests"
                    )
                    consecutive_errors = consecutive_errors + 1 if result["error"] else 0

                if consecutive_errors >= MAX_CONSECUTIVE_ERRORS:
                    log("Too many errors in a row; stopping")
                    return
    finally:
        forwards.stop()
        log("Finished")


if __name__ == "__main__":
    main()
