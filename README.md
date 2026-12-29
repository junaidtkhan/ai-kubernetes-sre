# AI Kubernetes SRE Agent

An agent that investigates Kubernetes incidents. It reads pods, events, logs, metrics and past changes, finds the likely cause, and writes an incident report. It runs on your own machine with a small open model, so no cluster data is sent to anyone.

It has eyes, but no hands. The agent cannot change anything. If the fix is to undo a change, a separate command shows you the exact difference and rolls back only after you approve.

**[Replay a real incident in your browser](https://junaidtkhan.github.io/ai-kubernetes-sre/)**, with nothing to install.

```console
$ python -m agent.agent "Users report that checkout fails."
  get_pods(namespace=demo)
  get_events(namespace=demo)
  get_deployment_history(namespace=demo, deployment_name=checkout-service)
  ...
## 3. Root Cause
The checkout-service deployment was changed from using the correct Kubernetes
Service name (postgres) to an incorrect hostname (wrong-host) ...

$ python -m agent.remediate checkout-service
Cluster:    kind-ai-sre
Deployment: demo/checkout-service
Roll back:  revision 152 -> 151

  containers.checkout.env.DATABASE_URL
    now:   postgresql://postgres:***@wrong-host:5432/orders
    after: postgresql://postgres:***@postgres:5432/orders

Type "checkout-service" to approve, or press Enter to cancel:
```

## Try the demo

The demo creates its own local cluster and never touches another one. You need:

- Docker, [kind](https://kind.sigs.k8s.io/docs/user/quick-start/#installation) and [kubectl](https://kubernetes.io/docs/tasks/tools/)
- [Ollama](https://ollama.com/download), running
- Python 3.11 or later
- 16 GB of memory recommended

```bash
git clone https://github.com/junaidtkhan/ai-kubernetes-sre.git
cd ai-kubernetes-sre
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt

# The model, about 4 GB
ollama pull qwen3.5:4b
ollama create sre-agent -f ollama/Modelfile

# The cluster, the demo shop, Prometheus, Loki, and the agent's read-only account
./scripts/demo.sh up
```

In a second terminal, connect to Prometheus and Loki, and leave it running:

```bash
./scripts/demo.sh ports
```

Break the service, wait a minute, and investigate:

```bash
kubectl apply -f kubernetes/broken-checkout.yaml
python -m agent.agent "Users report that checkout fails."
```

Then approve the rollback:

```bash
python -m agent.remediate checkout-service
```

`kubernetes/failing-checkout.yaml` is a harder incident: every pod looks healthy, but every request fails. `./scripts/demo.sh down` deletes the cluster.

The agent's token lasts 24 hours. To renew it, run `./scripts/agent-access.sh`.

## Use it on your own cluster

Start with a development cluster, and read the [threat model](docs/security.md) first. Install the dependencies and the model as above, then:

```bash
# Read-only access to one namespace of your current context.
# Checks that the account cannot write or read Secrets, and creates .env.
./scripts/agent-access.sh my-namespace

python -m agent.agent -n my-namespace "Payments are slow since 10:00."
```

Settings are in `.env`:

| Setting | Meaning |
|---|---|
| `KUBECONFIG` | The agent's read-only kubeconfig. Never use an administrator's |
| `PROMETHEUS_URL`, `LOKI_URL` | Optional. Without them, the agent uses the Kubernetes tools only |
| `LLM_BASE_URL`, `LLM_MODEL`, `LLM_API_KEY` | Any OpenAI-compatible server. A hosted model receives your logs |
| `K8S_AUTH_MODE` | `local`, or `incluster` to use a pod's own ServiceAccount |

What the tools expect from your monitoring:

- Loki streams with the labels `namespace`, `pod` and `container`.
- The usual cAdvisor and kube-state-metrics series for CPU, memory and restarts.
- For error rate and latency, `http_requests_total` with a `status` label and `http_request_duration_seconds`, both with `namespace`, `pod` and `container` labels.

Limits: only Deployments have change history and rollback. StatefulSets, DaemonSets, and changes inside ConfigMaps or Secrets are not compared.

The tools also work without this agent. Any MCP client can start the server with `python -m agent.mcp_server`.

## Accuracy

Four situations were set up repeatedly with the same question, and every report was compared with what really happened. The table shows how often the cause was right:

| Situation | First version | Now |
|---|---|---|
| The service crashes | 10 of 10 | 5 of 5 |
| Pods are healthy, but requests fail | 8 of 10 | 5 of 5 |
| The incident is already over | 4 of 10 | 5 of 5 |
| Nothing is wrong | 10 of 10 | 5 of 5 |

- Five runs each are few, and these are the same four situations that the agent was improved on. Other kinds of incident have not been measured.
- "The incident is already over" was run twice. The first time, one of five reports took the fix for the cause. That came from a bug in the history tool, which is fixed.
- About half of the reports contain a wrong detail. Most often it is a time, or a claim that Kubernetes undid a change by itself. Check a report before you act on it.
- A team of four agents was three times slower and made more serious mistakes, so the project [keeps one](docs/decisions.md#adr-026-keep-one-agent).

The model has 4 billion parameters and runs on a laptop with 16 GB of memory. An investigation takes three to five minutes.

To measure it yourself, stop `demo.sh ports` and run `python -m evaluation.run --rounds 5 --out evaluation/results/mine`. It resets the demo cluster before each investigation, so allow about 11 minutes for each.

## Safety

- The account can only read, in one namespace, and cannot read Secrets. Kubernetes enforces this.
- Logs and metrics follow the same permissions.
- The model chooses from ten fixed tools. It cannot send commands, PromQL or LogQL.
- Passwords in settings, URLs and logs are hidden before the model sees them.
- The rollback program runs no model, uses your own account, needs a person at a terminal, and writes an audit log.

[docs/security.md](docs/security.md) explains what these limits do not cover.

## Tests

```bash
pytest -m "not cluster"   # no cluster needed
pytest                    # also needs ./scripts/demo.sh up
```

The cluster tests check the agent's permissions, cause a real incident, and roll it back. GitHub Actions runs both on every push, starting from an empty machine and the setup script above.

## More

- [Architecture](docs/architecture.md): how the parts fit together
- [Decisions](docs/decisions.md): why it is built this way, including what was tried and dropped
- [Milestones](docs/milestones.md): how the project grew
- [Threat model](docs/security.md)

## License

[MIT](LICENSE)
