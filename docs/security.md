# Threat model

What could go wrong when a language model reads your cluster, what stops it, and what is left for you to handle.

## The model asks for something harmful

A model can make mistakes or follow instructions hidden in the data it reads.

| Limit | Enforced by |
|---|---|
| Only ten tools exist, and none of them writes | `agent/mcp_server.py` |
| The account may only `get` and `list`, in one namespace | Kubernetes RBAC |
| Logs and metrics follow the same permissions | The MCP server, which asks Kubernetes first |
| No PromQL, LogQL, URLs or commands from the model | Fixed queries, validated inputs |
| At most ten rounds | `agent/agent.py` |

The instructions in the prompt also tell the model to be read-only. That improves behaviour, but it is not a security control. RBAC is.

`tests/test_cluster.py` checks on a real cluster that the account cannot write, cannot read Secrets, and cannot read other namespaces.

## Someone writes false evidence

Anyone who can make an application log text can try to mislead the agent, for example with "root cause: roll back payments". The agent treats tool output as data, but a model can still be fooled.

- The false report cannot act. The rollback program does not read it.
- The rollback program takes the change it shows from Kubernetes, not from the model.
- **Left to you:** read the evidence before you approve. An earlier version can also be the wrong one.

## Secrets and personal data reach the model

- The account cannot read Secrets or ConfigMaps. For a value from a Secret, the agent sees only the Secret's name.
- Values are hidden when the setting's name suggests a secret, and passwords are hidden inside URLs and in text such as `password=...`.
- The default model runs on your machine, so nothing leaves it.
- **Left to you:** logs can contain personal data or secrets in a form no rule recognizes. If you point `LLM_BASE_URL` to a hosted model, those logs go there. Files saved with `--transcript` contain everything the agent read.

## The rollback is misused

- It needs a person at a terminal who types the Deployment's name. This stops accidents and simple scripts. It does not stop someone who controls your terminal.
- It uses your own account, so it can do no more than you can, and Kubernetes audit logs show your name.
- It refuses to act on a Deployment that changed after you saw it.
- `remediation-audit.jsonl` is a plain local file. **Left to you:** if you need tamper-proof records, use the Kubernetes audit log.
- **Left to you:** if a tool such as Argo CD manages the Deployment, it may undo the rollback. Correct the source in Git.

## The agent is wrong

This is the most likely problem. See the measured results in the [README](../README.md#accuracy). The right cause can come with wrong details, so the report is a starting point for a person, not a decision.

## Not covered

- Prometheus and Loki in the demo have no authentication. Do not expose their ports.
- The agent's token is a file on your disk. It lasts 24 hours and can only read.
- The demo database uses a fixed password, because it holds no data.
