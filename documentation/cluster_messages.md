# Cluster messages (version 1)

These are the messages that move inside Cluster: between `Cluster.submit()`, the Scheduler, NodeWatch and the node that runs the model. They are the contract between Rayan (core, Workplace), Sahaanaa (NodeWatch, node runtime) and Andrew (Scheduler), so each person can build their side against the same shapes.

Status: **proposal, version 1.** Implemented in `cluster/messages.py` with a validator. Nothing sends these over the network yet, so they can still change. Once two components depend on a message, changes need agreement first.

## Who sends what

```text
Cluster.submit(Task)
        |
        v
   Scheduler :7000  <---- Register, Heartbeat ----  NodeWatch :7100  (one per node)
        |       <---- JobResult ------------------  node
        |------ JobAssign, Cancel, Teardown ------>  node
                                                     |
                                                     v
                                              model server :8080 (pod-local only)
```

| Message | From | To | When |
|---|---|---|---|
| Task | caller (main.py, a rule, a test) | `Cluster.submit()` | Once per query |
| Register | NodeWatch | Scheduler | When a node starts, and again whenever it rejoins |
| Heartbeat | NodeWatch | Scheduler | At least every 5 s |
| JobAssign | Scheduler | node | One route step, one attempt |
| JobResult | node | Scheduler | When an attempt ends: done, failed or cancelled |
| Cancel | Scheduler | node | To stop one attempt |
| Teardown | Scheduler | node | To remove a node from the cluster |

Ports are proposed: Scheduler 7000, NodeWatch 7100, model server 8080. The model server port is only reachable inside the node's pod.

## Every message

```json
{"v": 1, "ts": "2026-12-12T18:03:11.402Z", "type": "heartbeat", "...": "..."}
```

| Field | Type | Meaning |
|---|---|---|
| `v` | int | Schema version, currently `1`. Reject a version you don't know. |
| `ts` | string | When the sender built the message: ISO-8601 in UTC (`Z` or `+00:00`). |
| `type` | string | `task`, `register`, `heartbeat`, `job_assign`, `job_result`, `cancel` or `teardown`. Tells a receiver which message it got. |

Units: times in **ms**, memory in **MB** (1 MB = 1024 × 1024 bytes), CPU in **percent of the node's budget**.

## Task

What `Cluster.submit()` receives: the route document from the Router (or from `make_route`), plus the query it is for.

```json
{
  "v": 1, "ts": "2026-12-12T18:03:11.402Z", "type": "task",
  "query_id": "q-8f3a",
  "query": "Write a five paragraph essay on climate policy",
  "route": {
    "version": 1,
    "route": "refine",
    "steps": [
      {"name": "draft",   "model": "talk",   "uses_previous": false},
      {"name": "improve", "model": "refine", "uses_previous": true}
    ],
    "decision": {"source": "router", "reason": "refine ahead of talk by 0.11"}
  }
}
```

| Field | Type | Meaning |
|---|---|---|
| `query_id` | string | Unique per query. Every job for this query carries it. |
| `query` | string | The user's text. |
| `route` | object | The route document, exactly as `documentation/route_format.md` defines it. It keeps its own `version` field. |

## Register

Sent by NodeWatch when the node starts, and again whenever the node rejoins. The draft in the Architecture Outline is unchanged.

```json
{
  "v": 1, "ts": "2026-12-12T18:03:11.402Z", "type": "register",
  "node_id": "node-1",
  "addr": "10.88.0.11:7100",
  "hardware": {"cpu_cores": 4, "ram_mb": 8192, "gpu": null, "vram_mb": 0, "arch": "x86_64"},
  "models": ["talk", "code"]
}
```

| Field | Type | Meaning |
|---|---|---|
| `node_id` | string | Unique in the cluster. Stays the same across restarts (it comes from `node.toml`). |
| `addr` | string | `host:port` where the Scheduler reaches this node's NodeWatch. |
| `hardware.cpu_cores` | number > 0 | The node's CPU **budget** (its Podman limit), not the host's core count. Can be fractional (`1.5`). |
| `hardware.ram_mb` | int > 0 | The node's memory budget. |
| `hardware.gpu` | string or null | GPU name, or `null` for none. |
| `hardware.vram_mb` | int ≥ 0 | VRAM the node may use. `0` when `gpu` is `null`. |
| `hardware.arch` | string | CPU architecture: `x86_64`, `aarch64`, ... |
| `models` | list of strings | Model aliases the node can run right now. They are the same aliases routes use (`talk`, `code`, `refine`). Can be empty. |

## Heartbeat

Sent by NodeWatch at least every 5 s. It is how the Scheduler knows a node is alive, how busy it is, and whether each job is still making progress.

```json
{
  "v": 1, "ts": "2026-12-12T18:03:12.402Z", "type": "heartbeat",
  "node_id": "node-1",
  "seq": 1042,
  "status": "busy",
  "usage": {"cpu_pct": 37.5, "ram_used_mb": 5120, "vram_used_mb": 0},
  "jobs": ["j-21"],
  "models": ["talk", "code"],
  "progress": [{"job_id": "j-21", "attempt": 1, "tokens_out": 48}]
}
```

| Field | Type | Meaning |
|---|---|---|
| `node_id` | string | The node that sent it. |
| `seq` | int ≥ 1 | Starts at 1 after each Register and goes up by exactly 1 each beat. |
| `status` | string | What the node says about itself. See below. |
| `usage.cpu_pct` | number ≥ 0 | CPU in use as a percent of the node's budget (`hardware.cpu_cores`). Usually 0 to 100. |
| `usage.ram_used_mb` | int ≥ 0 | Memory in use inside the node's fence (from cgroups). |
| `usage.vram_used_mb` | int ≥ 0 | VRAM in use. |
| `jobs` | list of strings | Job ids running on the node right now. |
| `models` | list of strings | Model aliases the node can run right now. |
| `progress` | list | One entry per job in `jobs`. |
| `progress[].job_id` | string | A job in `jobs`. |
| `progress[].attempt` | int ≥ 1 | The attempt the node is running. |
| `progress[].tokens_out` | int ≥ 0 | Tokens generated so far for that attempt. |

`status`:

| Value | Meaning |
|---|---|
| `ok` | Healthy and can take a job. |
| `busy` | Healthy but can't take another job right now (for example, all its slots are full or a model is loading). A slow node that is still working says `busy`. |
| `draining` | Finishing its current jobs and taking no new ones, for example before a shutdown. |

**The node's status is not the node's health.** `status` is what the node reports. Health (`ok`, `suspect` or `dead`) is what the Scheduler concludes from the heartbeat history through the `classify_health()` plug-in. A node that has stopped sending heartbeats can't report anything, so only the Scheduler can call it suspect or dead. Rising `tokens_out` between beats is the evidence that a slow node is still working.

## JobAssign

The Scheduler sends one route step, as one attempt, to one node.

```json
{
  "v": 1, "ts": "2026-12-12T18:03:11.410Z", "type": "job_assign",
  "job_id": "j-21",
  "query_id": "q-8f3a",
  "step": "draft",
  "model": "talk",
  "prompt": "Write a five paragraph essay on climate policy",
  "params": {"max_tokens": 256, "temperature": 0.7},
  "attempt": 1
}
```

| Field | Type | Meaning |
|---|---|---|
| `job_id` | string | One job is one route step of one query. Unique in the cluster. The same id is kept across attempts. |
| `query_id` | string | The query this job belongs to. |
| `step` | string | The route step's `name` (`answer`, `draft`, `improve`). |
| `model` | string | A model alias. The node resolves it to a GGUF file from its own config. |
| `prompt` | string | The full text the model gets. Cluster builds it: the query, plus the previous step's output when the step has `uses_previous`. |
| `params` | object | Generation settings. Known keys: `max_tokens` (int > 0) and `temperature` (number ≥ 0). Other keys pass through to the model server. Any missing key uses the node's default. |
| `attempt` | int ≥ 1 | Starts at 1 and goes up by 1 each time the job is reassigned. |

## JobResult

The node sends one when an attempt ends.

```json
{
  "v": 1, "ts": "2026-12-12T18:03:13.250Z", "type": "job_result",
  "job_id": "j-21",
  "node_id": "node-1",
  "attempt": 1,
  "status": "done",
  "output": "Climate policy is ...",
  "error": null,
  "metrics": {"latency_ms": 1840, "tokens_in": 212, "tokens_out": 96, "ttft_ms": 310, "prompt_ms": 280}
}
```

| Field | Type | Meaning |
|---|---|---|
| `job_id`, `attempt` | | Which attempt this result is for. |
| `node_id` | string | The node that ran it. |
| `status` | string | `done`, `failed` or `cancelled`. |
| `output` | string or null | The model's text. A string when the status is `done`. On `cancelled` it may hold the partial text, or be `null`. |
| `error` | string or null | Why the attempt failed, in plain words. A non-empty string when `failed`; `null` when `done`. |
| `metrics.latency_ms` | number ≥ 0 | From the node receiving the JobAssign to sending this result. Always present. |
| `metrics.tokens_in` | int ≥ 0 or null | Prompt tokens, cached ones included. |
| `metrics.tokens_out` | int ≥ 0 or null | Tokens generated. |
| `metrics.ttft_ms` | number ≥ 0 or null | Time to the first generated token. `null` if no token was generated. |
| `metrics.prompt_ms` | number ≥ 0 or null | Time spent processing the prompt (llama-server's `timings.prompt_ms`). |

When the status is `done`, every metric except `ttft_ms` is a number, and `ttft_ms` is `null` only if `tokens_out` is 0. When an attempt fails or is cancelled, any metric the node didn't measure is `null`.

## Cancel

The Scheduler tells a node to stop one attempt.

```json
{"v": 1, "ts": "2026-12-12T18:03:20.000Z", "type": "cancel", "job_id": "j-21", "attempt": 1, "reason": "reassigned to node-2"}
```

| Field | Type | Meaning |
|---|---|---|
| `job_id`, `attempt` | | The attempt to stop. |
| `reason` | string | Why, in plain words. |

If the node was running that attempt, it stops and sends a JobResult with status `cancelled`. If it wasn't, it does nothing, so sending a Cancel twice is safe.

## Teardown

The Scheduler removes a node from the cluster.

```json
{"v": 1, "ts": "2026-12-12T18:03:25.000Z", "type": "teardown", "node_id": "node-1", "reason": "missed_heartbeats"}
```

| Field | Type | Meaning |
|---|---|---|
| `node_id` | string | The node being removed. |
| `reason` | string | Why. Suggested values are `missed_heartbeats`, `shutdown` and `operator`. Any non-empty string is valid. |

On Teardown, the node stops all of its jobs and forgets them. It sends no JobResult for them, because the Scheduler has already dealt with that work. To come back, it sends a new Register.

**Proposed rejoin flow.** A node that was declared dead can't be told so while it is unreachable. So when a heartbeat arrives from a node the Scheduler has torn down or doesn't know, the Scheduler answers with a Teardown. The node stops its stale work and registers again, and seq starts over at 1. That covers both the demo's reconnected cable and a Scheduler restart.

## Node interface

Every node, real or fake, looks the same to the Scheduler (`cluster/messages.py`, `Node`):

```python
class Node(Protocol):
    def health(self) -> Heartbeat: ...        # the node's latest status (NodeStatus)
    def run(self, job: JobAssign) -> JobResult: ...   # blocks until the attempt ends (Result)
    def cancel(self, job_id: str) -> None: ...        # safe to call twice, or for an unknown job
```

`run()` blocks, so the Scheduler calls it from a worker thread. `cancel()` may be called from another thread while `run()` is going, and it makes `run()` return a `cancelled` result. A remote node implements the same three methods over the network.

## Job lifecycle

A job is one route step of one query. Each attempt goes through these states, and the job's state is the state of its newest attempt.

```text
queued -> assigned -> running -> done
                            \--> failed
                            \--> cancelled
          assigned/running ----> reassigned   (that attempt ends; the job is queued again as attempt + 1)
queued ------------------------> cancelled
```

| Transition | Who makes it | Trigger |
|---|---|---|
| (new) → `queued` | Cluster | `submit()` makes the first step's job. Each later step's job is made when the step before it is `done`, because its prompt may need that output. |
| `queued` → `assigned` | Scheduler | It picks a node and sends JobAssign. |
| `assigned` → `running` | Scheduler | The node's heartbeat lists the job. If the JobResult arrives first, that is accepted too. |
| `assigned`/`running` → `done` / `failed` / `cancelled` | Scheduler | It gets a JobResult for the current attempt. |
| `assigned`/`running` → `reassigned` | Scheduler, through `on_node_dead()` | The node is declared dead. A new attempt (attempt + 1) of the job starts at `queued`. |
| `queued` → `cancelled` | Cluster | The task is cancelled before the job reaches a node. |

`done`, `failed`, `cancelled` and `reassigned` end an attempt. Only the Scheduler writes the job table. Nodes report through messages and never change job states themselves.

## Rules

- **Readers ignore fields they don't know.** New optional fields don't need a version bump. Removing, renaming or changing the meaning of a field bumps `v`.
- **Plain JSON only.** No NaN or infinity, and no bytes. Integers can't be `true` or `false`.
- **IDs are opaque strings.** Suggested prefixes are `q-` (query), `j-` (job) and `node-`. Nothing should parse meaning out of an id.
- **Results belong to an attempt.** A JobResult whose `attempt` isn't the job's current attempt is logged and dropped. That keeps a node that comes back late from finishing a job twice.
- **Aliases, not files.** `model` is always an alias. Each node maps its aliases to GGUF files in its own config, and the Scheduler only ever sees aliases.
- **Every decision has a reason.** Cancel and Teardown carry a `reason`, and failed results carry an `error`, so the dashboard and logs can say why.
- **Cluster doesn't import from `router/`.** The Task carries the route document as plain JSON, and `cluster/messages.py` checks the parts Cluster reads (`version`, `steps`, `decision.reason`) itself.

## Where it lives

| File | Purpose |
|---|---|
| `cluster/messages.py` | The message types, the `Node` interface, `parse()`, `validate()`, and the job states with their allowed transitions |
| `tests/test_cluster_messages.py` | Offline tests. They also check that every JSON example in this file passes the validator |

## Open questions for the team

1. **Transport.** Plain HTTP with JSON bodies (one path per message type, or one path that dispatches on `type`)? Does the Scheduler answer a heartbeat in its HTTP response (for example, with a Teardown), or call the node back on its own port?
2. **Heartbeat interval and thresholds.** The interval just has to be under 5 s. Should Register carry `interval_ms`, so `classify_health()` can count missed beats per node? The suspect/dead thresholds belong to `classify_health()` (Sahaanaa).
3. **Slots.** How many jobs can a node run at once? Should Register say so (for example, `slots`), or is it always 1 for now? `busy` and "least loaded" depend on the answer.
4. **CPU percent.** `podman stats` shows CPU relative to one core, so it can go over 100%. This format divides by `cpu_cores` to get percent of the budget. Is that conversion right for NodeWatch's cgroup numbers (Sahaanaa)?
5. **Late results.** If attempt 1 finishes after the job was reassigned, should its `done` be used if it arrives before attempt 2's? The current rule drops it, which is simpler. Using it would be faster after a reconnect (Andrew).
6. **Retries.** Is a `failed` attempt retried on another node, or does the whole task fail? Right now nothing retries. That's a policy for the `on_node_dead()` side (Andrew).
7. **Stuck jobs.** What happens to a job that stays `assigned` and never shows up in a heartbeat?
8. **Shared context (Milestone 6).** Right now the previous step's output travels in the next step's `prompt`. Is that enough, or will a step need to name which earlier step it reads, or reuse a node's prompt cache?
9. **Cancel signature.** `Node.cancel(job_id)` matches the plan. The Cancel message also names the `attempt`, so a node never stops the wrong attempt of a job it got back. Should `cancel()` take the attempt too?
