# Architecture

The agent investigates incidents in one Kubernetes namespace and writes a report. A person reads the report and decides whether to roll back. The two steps are separate programs with separate permissions.

> **The agent should have eyes, but no hands.**

```text
 INVESTIGATE (automatic, read-only)          FIX (only with approval)

 Local model  <-->  Agent                    You
 (Ollama)           agent/agent.py            |  read the report
                      |  MCP over stdio       v
                      v                      Rollback command
                    MCP server               agent/remediate.py
                    agent/mcp_server.py       |  shows the exact change,
                      |                       |  waits for your approval
        +-------------+-----------+           |
        v             v           v           |
   Kubernetes    Prometheus     Loki          |
        ^             ^           ^           |
        |       metrics from   logs from      |
        |       kubelet, KSM,  Fluent Bit     |
        |       the service                   |
        |                                     |
 read-only account                      your own account
 sre-agent                              checked by Kubernetes RBAC
        |                                     |
        +-----------> Kubernetes API <--------+
```

## Components

| Component | File | What it does |
|---|---|---|
| Agent | `agent/agent.py` | Runs the loop: ask the model, run the tool it chose, return the result, repeat. Writes the report |
| MCP server | `agent/mcp_server.py` | Offers the tools. Checks inputs and permissions, limits outputs, explains errors |
| Kubernetes tools | `agent/tools.py`, `agent/history.py` | Current state, and what changed between versions |
| Metrics and logs | `agent/metrics.py`, `agent/logs.py` | Build the PromQL and LogQL queries and summarize the results |
| Redaction | `agent/redact.py` | Hides passwords in settings, URLs and logs |
| Report check | `agent/report.py` | Finds missing report sections |
| Rollback | `agent/remediate.py` | Shows a change, asks for approval, applies it, checks it, records it |
| Evaluation | `evaluation/` | Runs incidents repeatedly and scores the reports |

The agent starts the MCP server as a child process. Any other MCP client can start it too, with `python -m agent.mcp_server`.

## The investigation loop

1. The agent sends the question, the instructions and the list of tools to the model.
2. The model asks for one or more tools. The agent runs only tools that the MCP server offers.
3. The results go back to the model, which asks for more or writes the report.
4. After nine rounds, the tenth has no tools and must produce the report, so the evidence is not lost.
5. If the report misses one of its seven sections, the agent asks once for a rewrite. It keeps the rewrite only if it has more of the sections.

The seven sections are Incident, Status, Root Cause, Evidence, Impact, Recommended Remediation and Action Taken.

## The tools

| Tool | Question it answers |
|---|---|
| `get_pods` | Which pods exist, and are they ready? |
| `describe_pod` | Why is a container waiting, and how did its last run end? |
| `get_events` | What did Kubernetes warn about, and when? |
| `get_pod_logs` | What does one pod log now, or before its last restart? |
| `get_deployment` | What are the current settings? |
| `get_deployment_history` | What changed, when, and with which program? |
| `get_services`, `get_endpoints` | Which addresses exist, and which pods answer them? |
| `query_metrics` | How did errors, latency, traffic, restarts, CPU and memory change over time? |
| `query_logs` | What did the logs say, even from deleted pods? |

A small local model reads every result, so results are built to be short and hard to misread:

- **Repeated log lines are grouped** with a count and the first and last time. In the first evaluation, one noisy pod filled the output and hid the line that explained the failure.
- **History shows only differences.** `get_deployment_history` compares the ReplicaSets that Kubernetes keeps for each version. The model sees `DATABASE_TIMEOUT_MS: 1000 -> 20`, not two full manifests.
- **Results say what they do not cover**, such as when the data starts, or that older lines were left out.
- **Errors say what to do next.** A request for a deleted pod's logs points to `query_logs`.

The model never writes PromQL, LogQL or shell commands. It picks a metric from a fixed list and searches logs for literal text.

## Permissions

The agent uses the `sre-agent` ServiceAccount. Its Role allows only `get` and `list`, only in one namespace, and not for Secrets or ConfigMaps. Kubernetes enforces this, whatever the model asks for.

Prometheus and Loki do not check who asks. Before each query, the MCP server asks Kubernetes whether the agent's account may read that namespace, and refuses if not. The same Role therefore covers all three sources.

## Rollback

`agent/remediate.py` is a separate program. No model runs in it, and no tool can start it.

1. It compares the current version with an earlier one and prints the cluster, the Deployment and every setting that would change.
2. It waits for a person to type the Deployment's name. It refuses input from a script.
3. It writes the approval to an audit log. If that fails, it stops.
4. It applies the earlier version with your own account. If the Deployment changed after it was shown, Kubernetes rejects the request.
5. It waits until all pods have stayed available for 30 seconds, and records the result.

It can only return a Deployment to a version that already ran. It cannot apply a change that a model suggested. It does not check whether requests succeed: run the agent again for that.

See [security.md](security.md) for what these limits do and do not cover.

## The demo

`checkout-service` saves an order in PostgreSQL for each request. `checkout-traffic` sends it about two requests per second. There are two incidents:

| Manifest | What changes | What you see |
|---|---|---|
| `broken-checkout.yaml` | `DATABASE_URL` points to `wrong-host` | The pod crashes and restarts |
| `failing-checkout.yaml` | `DATABASE_TIMEOUT_MS` is 20, but the query needs about 50 ms | Every request fails while the pod stays ready |

Prometheus and Loki keep 24 hours of data from the `demo` namespace, and lose it when their pods are deleted.
