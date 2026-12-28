# AI Kubernetes SRE Agent — Architecture Decisions

## ADR-001: Use a Local kind Cluster for M1

### Decision

Use [kind](https://kind.sigs.k8s.io/) to create the Kubernetes environment for M1.

### Why

The goal of M1 is to build and test the incident-investigation workflow without introducing cloud costs or unnecessary infrastructure complexity.

kind provides:

* A real Kubernetes environment
* Fast cluster creation and deletion
* Reproducible development
* No cloud infrastructure cost
* Easy local experimentation

The project stays on local Kubernetes. See ADR-016.

---

## ADR-002: Use a Deterministic Failure Scenario

### Decision

Create a deliberately broken version of `checkout-service` that uses an invalid PostgreSQL hostname.

### Why

An SRE agent needs a reproducible incident that can be triggered on demand.

The healthy configuration uses:

```text
postgres:5432
```

The broken configuration uses:

```text
wrong-host:5432
```

This causes the application to fail and exit with status code `1`, producing:

```text
CrashLoopBackOff
```

A deterministic incident makes testing and demonstrations repeatable.

---

## ADR-003: Use a Kubernetes Service Instead of a Pod IP

### Decision

Applications connect to PostgreSQL through the `postgres` Kubernetes Service.

### Why

Pod IPs are ephemeral and can change when Pods are recreated.

The Service provides a stable network identity:

```text
checkout-service
       │
       ▼
postgres:5432
       │
       ▼
PostgreSQL Service
       │
       ▼
PostgreSQL Pod
```

This reflects normal Kubernetes application architecture.

---

## ADR-004: Keep the Application Simple in M1

**Status:** Superseded by ADR-018.

### Decision

Use the PostgreSQL image with `pg_isready` as a lightweight diagnostic workload instead of building a complete application.

### Why

The purpose of M1 is to establish the Kubernetes incident environment, not to build a production application.

Using the existing PostgreSQL image allows us to demonstrate:

* Application startup
* Dependency connectivity
* Application failure
* Container exit codes
* Restart behavior
* CrashLoopBackOff
* Application logs

A more realistic application can be introduced later if it provides additional value.

---

## ADR-005: Use Read-Only Kubernetes RBAC

### Decision

The SRE agent uses a dedicated `sre-agent` ServiceAccount with a namespace-scoped read-only Role.

### Why

The AI should be able to investigate incidents without being able to modify the environment.

The agent can:

* Inspect Pods
* Inspect Deployments
* Inspect ReplicaSets
* Inspect Services
* Inspect Endpoints
* Inspect Events
* Read Pod logs

The agent cannot:

* Create resources
* Update resources
* Patch resources
* Delete resources

This follows the principle of least privilege.

The RBAC boundary was explicitly verified during M1:

| Operation            | Result  |
| -------------------- | ------- |
| `get pods`           | Allowed |
| `get pods/log`       | Allowed |
| `delete pods`        | Denied  |
| `create deployments` | Denied  |

---

## ADR-006: No Arbitrary kubectl or Shell Access

### Decision

The AI agent will not receive unrestricted shell access or an arbitrary `kubectl` execution tool.

### Why

A tool such as:

```text
execute_kubectl(command)
```

would effectively give the AI broad access to the Kubernetes environment.

Instead, the agent receives explicit, narrowly scoped tools such as:

```text
get_pods()
get_pod_logs()
describe_pod()
get_events()
get_deployment()
get_services()
get_endpoints()
```

This makes the agent's capabilities explicit, auditable, and easier to secure.

---

## ADR-007: Separate Evidence Collection from AI Reasoning

### Decision

The Kubernetes tool layer collects evidence, while the AI layer interprets that evidence.

### Why

The AI should not directly determine how Kubernetes API calls are implemented.

The architecture is:

```text
Kubernetes
     │
     ▼
Tool Layer
     │
     ▼
Evidence
     │
     ▼
AI Reasoning
     │
     ▼
Diagnosis
```

This separation makes the system easier to test and allows the Kubernetes tooling to be reused independently of the AI model.

The tool layer is implemented using the Kubernetes Python client rather than shelling out to `kubectl`.

---

## ADR-008: Human Approval Before Remediation

### Decision

The initial system will not automatically execute remediation actions.

### Why

Incident diagnosis and infrastructure modification have different risk levels.

The agent should initially:

1. Collect evidence
2. Identify the likely root cause
3. Explain the evidence
4. Recommend remediation
5. Wait for human approval

Only a later milestone may introduce controlled remediation with explicit approval.

This creates a clear boundary between:

```text
Observation
    ↓
Diagnosis
    ↓
Recommendation
```

and:

```text
Modification
```

---

## ADR-009: Start with a Single-Agent Architecture

### Decision

M1 and the initial AI implementation use a single SRE investigation agent.

### Why

A single agent is easier to understand, test, debug, and secure.

Multi-agent orchestration may be introduced later when there is a clear reason to separate responsibilities such as:

```text
SRE Orchestrator
       │
       ├── Kubernetes Agent
       ├── Logs Agent
       └── Metrics Agent
```

Multi-agent architecture should be added because it provides engineering value, not simply because it is possible. It was later built and measured, see ADR-026.

---

## ADR-010: Introduce GKE and GCP Observability Later

**Status:** The GKE and GCP plan is superseded by ADR-016. The staged progression still applies.

### Decision

M1 and M2 use local Kubernetes. GKE, Cloud Logging, and Cloud Monitoring will be introduced in later milestones.

### Why

Separating local incident simulation and AI investigation from cloud infrastructure and observability keeps the initial project small and inexpensive.

The progression is:

```text
M1
Local Kubernetes
      ↓
M2
AI Investigation
      ↓
M3
MCP Tool Server
      ↓
M4
Prometheus Metrics + Loki Logs
      ↓
M5
Multi-Agent Orchestration
      ↓
M6
Human Approval + Controlled Remediation
```

This allows each architectural layer to be validated before adding additional complexity.

---

## ADR-011: Use Explicit Python Tool Functions

### Decision

Implement Kubernetes capabilities as explicit Python functions rather than exposing raw Kubernetes API access to the AI model.

### Why

The AI model should interact with a controlled interface rather than directly constructing Kubernetes API requests.

Each tool has a defined responsibility and input/output boundary:

```text
AI Agent
   │
   ├── get_pods()
   ├── get_pod_logs()
   ├── describe_pod()
   ├── get_events()
   ├── get_deployment()
   ├── get_services()
   └── get_endpoints()
```

This provides:

* Explicit capabilities
* Easier testing
* Easier auditing
* Smaller attack surface
* A clean boundary for the future MCP server

The same tool layer can later be exposed through MCP without changing the underlying Kubernetes investigation logic.

---

## ADR-012: Bound AI Investigation Iterations

### Decision

Limit the number of consecutive AI tool-call iterations during an investigation.

The current implementation allows a maximum of 10 investigation iterations.

### Why

An agentic loop should have an explicit execution boundary.

Without a limit, unexpected model behavior could cause the agent to continue requesting tools indefinitely.

The iteration limit provides:

* Predictable execution
* Protection against runaway tool calls
* Easier debugging
* Controlled API usage
* A clear failure condition

If the limit is reached, the agent stops rather than continuing indefinitely.

---

## ADR-013: Redact Sensitive Configuration Values

### Decision

Sensitive configuration values returned by Kubernetes tools must be redacted before being exposed to the AI model.

### Why

Kubernetes Deployment environment variables may contain credentials, tokens, passwords, or connection strings.

The tool layer therefore redacts values containing sensitive names such as:

```text
password
secret
token
key
```

Database connection strings are also handled specially so that credentials are not exposed:

```text
postgresql://postgres:***@wrong-host:5432/orders
```

This allows the agent to inspect configuration relevant to diagnosis while reducing unnecessary secret exposure.

---

## ADR-014: Require Evidence-Based Root-Cause Diagnosis

### Decision

The AI agent must distinguish observed evidence, contributing factors, hypotheses, and root-cause conclusions.

### Why

An incident investigation should not treat every unusual configuration value as the root cause.

The agent is instructed to build a causal evidence chain using available observations such as:

* Pod status
* Container exit state
* Application logs
* Kubernetes Events
* Deployment configuration
* Service configuration
* Endpoints

For the deterministic M2 incident, the evidence chain is:

```text
DATABASE_URL
      ↓
wrong-host:5432
      ↓
Application logs:
"wrong-host:5432 - no response"
      ↓
PostgreSQL Service:
postgres:5432
      ↓
Healthy PostgreSQL endpoint
      ↓
Database connection failure
      ↓
Container exits
      ↓
BackOff / CrashLoopBackOff
```

The agent should not label a condition as the root cause unless the available evidence establishes a causal connection.

This reduces unsupported conclusions and makes the generated incident report auditable.

---

## ADR-015: Use MCP as the Tool Communication Layer

### Decision

Use the Model Context Protocol (MCP) to expose Kubernetes investigation
tools to the AI agent.

The MCP server acts as a communication layer between the AI agent
and the existing Python Kubernetes tool implementation.

The existing `agent/tools.py` functions remain responsible for
interacting with the Kubernetes Python client.

MCP uses stdio transport for communication between the agent and
the MCP server.

### Why

MCP provides a standardized interface for tool discovery and invocation.

Instead of maintaining a separate tool definition and execution
implementation inside the agent, the agent discovers available
tools dynamically through the MCP server.

This creates a clean separation:

* AI agent: reasoning and investigation orchestration.
* MCP client: tool discovery and invocation.
* MCP server: protocol handling, validation, and delegation.
* Python tool layer: Kubernetes API operations.
* Kubernetes RBAC: final authorization boundary.

### Security Considerations

MCP does not grant additional Kubernetes permissions.

Only explicitly registered read-only tools are exposed.

Input validation and output bounds are enforced by the MCP server.

The Kubernetes ServiceAccount remains restricted through RBAC,
which prevents unauthorized resource modifications even if
application-level controls fail.

No arbitrary shell execution or unrestricted `kubectl` access
is provided.

### Consequences

* Tool definitions are discovered dynamically.
* The Kubernetes tool implementation remains reusable.
* The AI agent is independent of Kubernetes API implementation details.
* MCP introduces an additional process and protocol boundary.
* The security model continues to rely on Kubernetes RBAC,
  rather than trusting the AI model or its prompts.

---

## ADR-016: Use Only Open Source, Local Observability

### Decision

M4 adds `query_metrics()` against Prometheus, then `query_logs()` against Loki, both on the local kind cluster.

No cloud provider is used. This supersedes the GKE and GCP plan in ADR-010.

### Why

* The project has no budget for cloud infrastructure
* Prometheus and Loki are open source and run on the local cluster
* Anyone can reproduce the environment without a cloud account

### Security Considerations

* The agent picks from a fixed list of metrics and cannot send its own PromQL.
* `query_logs()` accepts a pod name and literal text, and cannot send LogQL. `|` separates alternative terms; each term is still matched literally.
* Prometheus and Loki have no per-namespace authorization here. They store workload data from the `demo` namespace only, so the agent cannot use them to bypass its Role.
* Prometheus needs cluster-level read access to kubelet metrics. This belongs to its own ServiceAccount, not to the agent.
* Fluent Bit runs as root with the node's `/var/log` mounted read-only, because container logs are readable by root only. It collects `demo` log files only and has no Kubernetes API access.

---

## ADR-017: Run the Model Locally with Ollama

### Decision

The agent uses `qwen3.5:4b` (Apache 2.0) served by Ollama on the developer's machine, instead of a hosted model.

### Why

* No API key, account, or usage cost
* Cluster logs, events, and configuration stay on the machine
* At about 3.3 GB, the model fits on a 16 GB Mac beside the local cluster. The 9B variant is about 6.6 GB and would leave too little memory.

### Consequences

* A 4B model reasons less reliably than a large hosted model, so its reports need human review.
* Investigations are slower than with a hosted model.
* The context length is set explicitly in `ollama/Modelfile`, because Ollama documents a default of only 4,096 tokens for this hardware. In a test on an M2 Mac, Ollama's MLX runner still used all of an 18,833-token prompt, so the setting is not a hard limit there.
* Larger prompts make each step slower, so tool outputs are kept small.

---

## ADR-018: Replace the Diagnostic Workload with a Small Web Service

### Decision

The checkout workload is a small Python service in `checkout/`, built locally and loaded into kind. It replaces the PostgreSQL image running `pg_isready`.

### Why

* Request rate, error rate, and latency need an application that serves requests
* It allows incidents where the pod is healthy but requests fail
* The agent's prompt no longer needs an exception for an unusual container image

### Consequences

* The image must be built and loaded before the demo is deployed.
* Prometheus may list pods in the `demo` namespace, so that it can find the service.

---

## ADR-019: Measure Accuracy with a Repeatable Evaluation

### Decision

`evaluation/` runs each incident scenario repeatedly from a clean cluster and saves the full transcript of every investigation. Changes to the agent are compared against a saved baseline.

### Why

* Single runs judged by eye cannot show whether a change helps
* The first baseline (40 runs with qwen3.5:4b) found the right cause in 32 of 40 runs, but only 4 of 10 for an incident whose pod had been replaced
* About one in five supporting claims in the reports was unsupported or contradicted by the agent's own tool results

### Consequences

* The cluster is reset before each run: demo pods are replaced, events deleted, and Prometheus and Loki emptied.
* A full run takes about 7.5 hours on the development Mac.
* `evaluation/score.py` checks the root cause with text rules. Supporting claims still need a human or model review.

---

## ADR-020: Group Repeated Log Lines in Log Search

### Decision

`query_logs()` scans the newest 5,000 matching lines and groups lines from the same container that differ only in numbers or IDs. Each group shows a count, the first and last time seen, and the newest example. `|` separates alternative search terms.

### Why

* In the baseline, a traffic generator's repeated errors filled the log output and pushed out the crashed pod's lines.
* Every past-incident run that saw a crashed pod's log line found the cause; none of the runs that did not see one found it.
* The model wrote searches such as `error|fail`, which matched nothing while `contains` was a single literal string.

### Consequences

* If more than 5,000 lines match, older lines are not scanned. The output says so.
* A literal `|` cannot be searched for.

---

## ADR-021: Make Tool Results Explain Their Limits

### Decision

Tool results say what they do not cover. `query_metrics()` returns `data_from` and `covers_requested_range`. `query_logs()` returns `oldest_line_at`. Errors from `get_pod_logs()` and `describe_pod()` say why the request failed and which tool to use instead. The system prompt tells the agent to date an incident from Kubernetes events and log groups.

### Why

* In the baseline, 28 of 30 tool errors were `get_pod_logs()` calls for a previous container that did not exist, or for a deleted pod. The errors did not say why.
* The agent often took the first metric point or log line as the start of the incident. It also assumed that the data covered the whole time range it asked for.

### Consequences

* A 400 error includes the reason Kubernetes gives, up to 300 characters.
* Metric results are slightly larger.

---

## ADR-022: Rewrite an Incomplete Report Once

### Decision

After the final report, the agent checks for the seven required sections. If any is missing, it asks the model once to rewrite the report, with no tools. The rewrite is used only if it contains more of the sections than the first version. The final-report prompt also lists the sections.

### Why

* In the baseline, 5 of 10 reports for a healthy cluster left out the required sections. Every incident report used them.

### Consequences

* An incomplete report costs one more model request, about 20 to 60 seconds.
* `agent/report.py` decides whether a section is present. The evaluation scorer uses the same code.

---

## ADR-023: Show the Agent What Changed

### Decision

`get_deployment_history()` compares the versions of a Deployment that Kubernetes keeps as ReplicaSets, and returns only the settings that differ. It also returns when, and with which program, the Deployment was last changed. The agent's Role may now list ReplicaSets.

### Why

* Most incidents follow a change, and "what changed?" is the first question a person asks.
* In the baseline, the agent said "Kubernetes repaired itself" when someone had corrected the Deployment, and twice blamed a correct hostname when a timeout had changed. It had no way to see the change.
* The data is already in Kubernetes. Git or a deployment tool would need more access.

### Consequences

* The first run with this tool saw the harmful change, then reported "no incident" without reading any logs. All 40 baseline runs had read them. The agent now asks the model once to search the logs if it has not done so.
* Changes inside ConfigMaps and Secrets are not visible.
* Kubernetes keeps ten old versions by default.

---

## ADR-024: Roll Back in a Separate Program, With the Approver's Account

### Decision

`agent/remediate.py` rolls back one Deployment to an earlier version. It shows the exact change, waits for a person at a terminal to type the Deployment's name, applies it, and checks that the pods stay available for 30 seconds. It is not an MCP tool, and the agent cannot start it.

It uses the approver's own kubeconfig, not a shared account.

### Why

* A model that reads untrusted logs must not be one step away from a write. With a separate program, a misled model can only write a wrong report.
* The change shown comes from Kubernetes, not from the model's text.
* With a personal account, Kubernetes checks the right person's permissions and its audit log shows their name. A shared write account would hide who approved, and would be one more credential to protect.
* Going back to a version that already ran is the smallest useful action. Restarting, scaling and editing were left out: none of them fixes the incidents seen so far.

### Consequences

* The person must have permission to change the Deployment.
* Healthy pods do not prove that requests succeed. The program says so, and suggests running the agent again.
* If a tool manages the Deployment from Git, the change must also be corrected there.

---

## ADR-025: Apply the Agent's Kubernetes Permissions to Logs and Metrics

### Decision

Before each Prometheus or Loki query, the MCP server asks Kubernetes whether the agent's account may read that namespace. If not, the query is not sent.

### Why

* Prometheus and Loki often hold data from every namespace and do not check who asks. In the demo they collect only one namespace, but on a real cluster the agent could have read any namespace's logs.
* One Role then decides for all three sources.

### Consequences

* Logs and metrics are unavailable to the agent when the Kubernetes API is down.

---

## ADR-026: Keep One Agent

### Decision

The project keeps a single agent. A version with separate Kubernetes, logs and metrics agents, and an orchestrator that writes the report, was built, measured and dropped.

### Why

Both versions investigated the same 11 incidents on the same cluster, in alternating order:

| | Single agent | Four agents |
| --- | --- | --- |
| Right cause | 11 of 11 | 11 of 11 |
| Median time | 3.4 minutes | 10.8 minutes |
| Said that no metrics existed, although they did | 0 | 3 |
| Said that a running incident was over | 0 | 1 |

* Three times the metrics agent searched for the Deployment's name instead of the full pod name. It never lists the pods itself, it only reads about them in the other agents' summaries. It found nothing, and the report blamed missing monitoring.
* The orchestrator cannot check a finding, because it never sees the evidence.
* All evidence of one incident fits into one conversation, so splitting it solves no problem here.

### Consequences

* The comparison was planned for 20 incidents and stopped after 11. With every cause found by the single agent, the other version could no longer be clearly better.
* Reading the reports also showed a bug in the history tool. After a return to an earlier version, it hid the harmful change, and reports from both versions mixed up the change and its fix. This is fixed, and not counted in the table.
* `query_metrics` and `query_logs` now say when a pod name may be wrong, instead of only returning nothing. That could have prevented three of the four wrong statements, but not the extra time.
* The question is worth asking again if the evidence no longer fits into one conversation, or with a larger model.

---

## Security Principle

The core security principle of this project is:

> **The AI should have eyes, but no hands.**

The agent should be capable of understanding what is happening inside the Kubernetes environment while being technically prevented from changing it without an explicit human-controlled approval mechanism.
