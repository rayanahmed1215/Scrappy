# SCHEDULER: Master Outline

## Purpose
The *Scheduler*'s essential job is to allocate a certain job (query/prompt) to the most appropriate node. The *Scheduler* lives downstream of the *Router* and their roles are similar, however while the *Router* is meant to be dynamic and trainable, the *Scheduler* is something that behaves statically.

## Specs

### Input
- **nodewatch reports**: Once per heartbeat, each individual nodewatch instance sends a health report to the *Scheduler*. If the *Scheduler* stops recieving these health reports from a certain node, that will be taken to mean that the node has gone down; until that node comes back on line (starts sending health reports again) it will not be considered viable to recieve a task. These *Nodewatch* reports will contain:
    - The overall health of that node (this will include things such as resource usage, uptime, etc.),
    - The curret job occupying that node, and whether or not there is one,
    - The model running on that node and any tools in that node's workspace (at this point, each node is expected to have one model and a static environment, so the scheduler only really needs to hear about this stuff once; however in the future if dyamic workspaces and multi-model nodes are implemented then including this information in every *Nodewatch* report will not be redundant)

- job/route packet from router

### Output

## Architecture

The *Scheduler* keeps two in-memory indexes — one for **nodes** and one for **jobs** — and is the only component that writes job state (see the "Job lifecycle" section of [documentation/cluster_messages.md](../documentation/cluster_messages.md)). Each index is a plain Python `dict` keyed by an opaque string id, whose values are `@dataclass` records. There is **no transport, no threads, and no networking in this draft**: a caller hands the Scheduler `Register`, `Heartbeat`, `JobAssign` and `JobResult` messages, and the Scheduler updates the two dicts. Receiving/processing over IPC comes later.

The implementation is split across two files in this folder:

- `scheduler/registry.py` — the `NodeRecord` dataclass and the `Registry` class: which nodes exist, which are alive, and what each can run.
- `scheduler/scheduler.py` — the `JobRecord` dataclass and the `Scheduler` class: which jobs exist, their state and attempt, which node each is assigned to, and the `pick()` selection rule.

> This draft is written against the Cluster message contract in [cluster/messages.py](../cluster/messages.py) and its prose in [documentation/cluster_messages.md](../documentation/cluster_messages.md). Those files (and several docs linked below) arrive when `origin/main` is merged into this branch — until that merge they do not exist in the working tree, so `import cluster.messages` will fail.

### 1. Datastructures used (summary)

| Python type | Where | Role | C++ analogue |
|---|---|---|---|
| `dict[str, NodeRecord]` | `Registry.nodes` | look up a node by `node_id` in O(1) | `std::unordered_map<Id, NodeRecord>` |
| `dict[str, JobRecord]` | `Scheduler.jobs` | look up a job by `job_id` in O(1) | `std::unordered_map<Id, JobRecord>` |
| `@dataclass NodeRecord` | `registry.py` | one node's fields (budget, models, usage, health…) | `struct` |
| `@dataclass JobRecord` | `scheduler.py` | one job's fields (state, attempt, assigned node…) | `struct` |
| `set[str]` | `NodeRecord.models`, `NodeRecord.jobs` | membership tests (`model in node.models`) | `std::unordered_set<Id>` |
| `list[NodeRecord]` | `Registry.alive()` return | a filtered view to sort/min over | `std::vector<NodeRecord>` |
| `Literal[...]` alias | `Health`, plus imported `JobState`, `NodeReportedStatus` | enum-like state with fixed choices | `enum class` |
| `T \| None` | `NodeRecord.usage`, `JobRecord.node_id` | optional value | `std::optional<T>` |

Selection ("least loaded") is done with `min(..., key=...)` over the dict's values, **not** with a maintained heap or sorted container. With a handful of nodes, recomputing the minimum per task is simpler and avoids keeping a second structure in sync; switch to `heapq` only if the node count grows large.

### 2. Imports from elsewhere in the repo

Everything message-shaped is already defined in [cluster/messages.py](../cluster/messages.py) — do **not** redefine it. The Scheduler reuses the shared types so it can never drift from the NodeWatch/Cluster contract.

```python
# scheduler/registry.py
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Literal

from cluster.messages import Hardware, Heartbeat, Register, Usage, NodeReportedStatus

Health = Literal["ok", "suspect", "dead"]


# scheduler/scheduler.py
from __future__ import annotations

import time
from dataclasses import dataclass

from cluster.messages import JobAssign, JobResult, JobState, check_transition

from scheduler.registry import Health, NodeRecord, Registry
```

What each imported name is (all from [cluster/messages.py](../cluster/messages.py)):

| Name | Kind | What the Scheduler uses it for |
|---|---|---|
| `Register` | dataclass message | NodeWatch → Scheduler on node start/rejoin: `node_id`, `addr`, `hardware`, `models` |
| `Heartbeat` | dataclass message (alias `NodeStatus`) | NodeWatch → Scheduler every ≤5 s: `node_id`, `seq`, `status`, `usage`, `jobs`, `models`, `progress` |
| `Hardware` | dataclass | A node's budget: `cpu_cores`, `ram_mb`, `gpu`, `vram_mb`, `arch` |
| `Usage` | dataclass | `cpu_pct`, `ram_used_mb`, `vram_used_mb` |
| `JobAssign` | dataclass message | Scheduler → node: `job_id`, `query_id`, `step`, `model`, `prompt`, `params`, `attempt` |
| `JobResult` | dataclass message (alias `Result`) | node → Scheduler: `job_id`, `node_id`, `attempt`, `status`, `output`, `error`, `metrics` |
| `JobState` | `Literal` alias | `"queued" \| "assigned" \| "running" \| "done" \| "failed" \| "cancelled" \| "reassigned"` |
| `check_transition` | function | Raises `ValueError` if a state change is illegal; use it for **every** transition |
| `NodeReportedStatus` | `Literal` alias | `"ok" \| "busy" \| "draining"` — what the *node* says about itself |

For tests later, [cluster/fake_node.py](../cluster/fake_node.py) provides `FakeNode` (implements the `Node` protocol) plus `ManualClock`; see [tests/test_fake_node.py](../tests/test_fake_node.py) for usage. The `Node` protocol (`health()`, `run()`, `cancel()`) is the plug point for real vs fake nodes.

### 3. Nodes — `NodeRecord` and `Registry` (`scheduler/registry.py`)

`Registry` owns a `dict[str, NodeRecord]` and answers questions about nodes. It never talks to the network.

```python
@dataclass
class NodeRecord:
    node_id: str
    addr: str                        # host:port of the node's NodeWatch (from Register)
    hardware: Hardware               # the node's budget (Podman fence), not the host total
    models: set[str]                 # model aliases the node can run now
    status: NodeReportedStatus = "ok"        # last status the NODE reported
    usage: Usage | None = None               # last reported usage
    last_seq: int = 0                # last heartbeat seq seen (beats must increase by 1)
    last_seen: float = 0.0           # clock time (seconds) of the last heartbeat
    health: Health = "ok"            # what the SCHEDULER concludes from missed beats
    jobs: set[str] = field(default_factory=set)   # job_ids currently on this node


class Registry:
    def __init__(self, clock=time.monotonic):
        self.nodes: dict[str, NodeRecord] = {}
        self.clock = clock

    def get(self, node_id: str) -> NodeRecord | None:
        return self.nodes.get(node_id)

    def alive(self) -> list[NodeRecord]:
        return [n for n in self.nodes.values() if n.health == "ok"]

    def register(self, reg: Register, now: float | None = None) -> NodeRecord: ...
    def on_heartbeat(self, hb: Heartbeat, now: float | None = None) -> NodeRecord: ...
    def classify_health(self, node: NodeRecord, now: float) -> Health: ...
    def sweep(self, now: float | None = None) -> list[str]: ...   # node_ids newly marked dead
```

`NodeRecord` field meanings (all sourced from a `Register` then a `Heartbeat`):

| Field | Source message field | Notes |
|---|---|---|
| `node_id`, `addr`, `hardware`, `models` | `Register` | `models` is a `list[str]` on the wire, stored as a `set[str]` for `in` tests |
| `status`, `usage`, `last_seq`, `jobs` | `Heartbeat` | `status` is the node's claim; `jobs` is `set(hb.jobs)` |
| `last_seen` | Scheduler clock | set to `now` on every `Register`/`Heartbeat` |
| `health` | Scheduler decision | `"ok"` / `"suspect"` / `"dead"` — see §7 |

Default health plug-in (replace later with Sahaanaa's logic): a node is `ok` while beats are fresh, `suspect` after a short gap, `dead` after a longer gap. Heartbeats are defined as "at least every 5 s" in [cluster_messages.md](../documentation/cluster_messages.md), so miss-counting is just elapsed time:

```python
HEARTBEAT_INTERVAL_S = 5.0
SUSPECT_AFTER_S = 5.0     # one missed beat
DEAD_AFTER_S = 15.0       # three missed beats

def classify_health(self, node: NodeRecord, now: float) -> Health:
    age = now - node.last_seen
    if age >= DEAD_AFTER_S:
        return "dead"
    if age >= SUSPECT_AFTER_S:
        return "suspect"
    return "ok"
```

`sweep(now)` applies `classify_health` to every node, updates each `node.health`, and returns the ids that just became `"dead"` so the `Scheduler` can reassign their jobs.

### 4. Jobs — `JobRecord` and `Scheduler` (`scheduler/scheduler.py`)

`Scheduler` owns a `dict[str, JobRecord]` and holds a `Registry`. A job is **one route step of one query** and persists across attempts (a reassignment bumps `attempt`; it does not create a new `job_id`).

```python
@dataclass
class JobRecord:
    job_id: str
    query_id: str
    step: str                 # route step name ("answer", "draft", "improve", ...)
    model: str                # model alias the step needs
    prompt: str               # full prompt Cluster built (query + previous output if uses_previous)
    params: dict              # generation settings (max_tokens, temperature, ...)
    attempt: int = 1          # starts at 1, +1 on every reassignment
    state: JobState = "queued"
    node_id: str | None = None        # the node currently assigned, if any
    tokens_out: int = 0               # latest progress from Heartbeat.progress


class Scheduler:
    def __init__(self, registry: Registry | None = None):
        self.registry = registry or Registry()
        self.jobs: dict[str, JobRecord] = {}

    def submit(self, job: JobAssign) -> JobRecord: ...          # make a "queued" record (idempotent)
    def pick(self, job: JobAssign) -> NodeRecord | None: ...    # choose a node (§5)
    def assign(self, job_id: str, node_id: str) -> None: ...    # queued -> assigned, link both sides
    def on_heartbeat(self, hb: Heartbeat, now=None) -> None: ...# update node; assigned -> running
    def on_result(self, res: JobResult) -> None: ...            # running -> done/failed/cancelled
    def on_node_dead(self, node_id: str) -> list[str]: ...      # reassign that node's jobs
    def release(self, job_id: str) -> None: ...                 # drop job from its node's set
    def sweep(self, now=None) -> None: ...                      # registry.sweep + on_node_dead
```

`JobRecord` field meanings:

| Field | Source | Notes |
|---|---|---|
| `job_id`, `query_id`, `step`, `model`, `prompt`, `params` | `JobAssign` | copied when the job is queued |
| `attempt` | `JobAssign.attempt` / reassignment | echoes on every `JobResult`; used to drop stale results |
| `state` | Scheduler | only the Scheduler writes this; see §6 |
| `node_id` | Scheduler | `None` while `queued` |
| `tokens_out` | `Heartbeat.progress[].tokens_out` | shown for progress; `tokens_out` rising proves a slow node is alive |

### 5. The selection rule — `pick()`

`pick()` filters to viable nodes, then takes the least loaded. "Viable" = Scheduler says the node is healthy, the node is not draining, and it has the task's model loaded. "Least loaded" = fewest running jobs, then lowest CPU percent (ties broken deterministically by the key tuple):

```python
def pick(self, job: JobAssign) -> NodeRecord | None:
    eligible = [
        n for n in self.registry.alive()                     # health == "ok"
        if n.status != "draining"                            # node still takes work
        and job.model in n.models                            # has the model alias loaded
    ]
    return min(
        eligible,
        key=lambda n: (len(n.jobs), n.usage.cpu_pct if n.usage else 0.0),
        default=None,
    )
```

Note: the wire messages carry no slot count (an open question in [cluster_messages.md](../documentation/cluster_messages.md)), so "busy"/"least loaded" is approximated with the size of `node.jobs` plus `status`. This matches DevLog 8's `pick()` goal — *alive, has the model, least loaded* ([documentation/devlogs/dev8.md](../documentation/devlogs/dev8.md), line 78).

### 6. Job lifecycle and allowed transitions

Do not invent state moves. Import `JobState` and `check_transition` and route every change through them. The table lives in [cluster/messages.py](../cluster/messages.py) (`TRANSITIONS`):

```text
queued   -> assigned -> running -> done
                             \--> failed
                             \--> cancelled
           assigned/running --> reassigned   (attempt ends; next attempt starts at "queued", attempt+1)
queued -------------------------> cancelled

# from cluster.messages.TRANSITIONS
"queued":     ("assigned", "cancelled")
"assigned":   ("running", "done", "failed", "cancelled", "reassigned")
"running":    ("done", "failed", "cancelled", "reassigned")
"done" | "failed" | "cancelled" | "reassigned": ()   # terminal for that attempt
```

Wrap it so illegal moves fail loudly:

```python
def _set_state(self, job: JobRecord, new: JobState) -> None:
    check_transition(job.state, new)   # raises ValueError on an illegal move
    job.state = new
```

**Gotcha — reassignment.** `"reassigned"` is terminal in `TRANSITIONS`, but the intent is that the job "starts again at `queued` as attempt + 1" (see the comment above `TRANSITIONS`). So treat reassignment as *end attempt N in `reassigned`, then begin a fresh attempt N+1 at `queued`* — the reset to `"queued"` is the start of a new attempt, not a legal transition from the terminal state, so it is assigned directly rather than passed back through `check_transition`:

```python
def on_node_dead(self, node_id: str) -> list[str]:
    node = self.registry.get(node_id)
    if node is None:
        return []
    node.health = "dead"
    affected = list(node.jobs)
    for job_id in affected:
        job = self.jobs.get(job_id)
        if job is None:
            continue
        check_transition(job.state, "reassigned")   # legal from "assigned" or "running"
        job.attempt += 1                            # new attempt
        job.node_id = None
        job.tokens_out = 0
        job.state = "queued"                        # attempt N+1 begins here
    node.jobs.clear()
    return affected
```

### 7. "Status" is not "health"

Two different things, with two different owners (see [cluster_messages.md](../documentation/cluster_messages.md), "Heartbeat"):

- `NodeRecord.status` (`NodeReportedStatus`: `ok` / `busy` / `draining`) is what the **node reports** about itself.
- `NodeRecord.health` (`Health`: `ok` / `suspect` / `dead`) is what the **Scheduler concludes** from missed heartbeats, via `Registry.classify_health`. A node that stopped beating cannot report that it is dead, so only the Scheduler can mark it `suspect`/`dead`.

`pick()` filters on `health` (via `Registry.alive()`) **and** `status` (skip `draining`). Reassignment is driven by `health` going `dead` during `sweep()`.

### 8. Keeping the two indexes consistent

Nodes and jobs reference each other, so keep a small bidirectional link like you would in C++:

- `JobRecord.node_id` → the assigned node id (a plain string, **not** an embedded `NodeRecord`; always look the node up in `self.registry.nodes`).
- `NodeRecord.jobs` → the `set` of `job_id`s on that node.

Maintain both in exactly two places (everything else reads them):

```python
def assign(self, job_id: str, node_id: str) -> None:
    job = self.jobs[job_id]
    node = self.registry.nodes[node_id]
    self._set_state(job, "assigned")
    job.node_id = node_id
    node.jobs.add(job_id)

def release(self, job_id: str) -> None:
    job = self.jobs[job_id]
    if job.node_id is not None:
        node = self.registry.get(job.node_id)
        if node is not None:
            node.jobs.discard(job_id)
    job.node_id = None
```

`on_result` must **drop stale attempts** before touching state, so a node that comes back late can't finish a job twice (the "Results belong to an attempt" rule):

```python
def on_result(self, res: JobResult) -> None:
    job = self.jobs.get(res.job_id)
    if job is None or res.attempt != job.attempt:
        return                       # unknown job, or an old attempt: ignore
    if res.status == "done":
        self._set_state(job, "done")
    elif res.status == "failed":
        self._set_state(job, "failed")
    else:
        self._set_state(job, "cancelled")
    self.release(res.job_id)
```

### 9. Message handlers to implement (behavior reference)

| Method | Input | Behavior |
|---|---|---|
| `Registry.register(reg)` | `Register` | create or refresh the `NodeRecord`; `last_seen = now`; `health = "ok"`; reset `last_seq = 0` |
| `Registry.on_heartbeat(hb)` | `Heartbeat` | update `status`, `usage`, `jobs = set(hb.jobs)`, `last_seq`, `last_seen`; `health = "ok"` |
| `Scheduler.submit(job)` | `JobAssign` | create a `queued` `JobRecord` from the message if `job_id` is new (idempotent) |
| `Scheduler.on_heartbeat(hb)` | `Heartbeat` | call `registry.on_heartbeat`; for each `job_id` in `hb.jobs`, move `assigned -> running`; copy `progress[].tokens_out` into `tokens_out` |
| `Scheduler.on_result(res)` | `JobResult` | drop if `attempt != job.attempt`; else `running -> done/failed/cancelled`; `release()` the node |
| `Scheduler.on_node_dead(node_id)` | id | mark `health = "dead"`; reassign its jobs (`reassigned` → `queued`, `attempt + 1`) — see §6 |
| `Scheduler.sweep(now)` | clock | `for node_id in registry.sweep(now): on_node_dead(node_id)` |

Reconciling `assigned -> running` from a heartbeat:

```python
for job_id in hb.jobs:
    job = self.jobs.get(job_id)
    if job is not None and job.state == "assigned" and job.node_id == hb.node_id:
        self._set_state(job, "running")
    if job is not None:
        for p in hb.progress:                 # one Progress per job in hb.jobs
            if p.job_id == job_id and p.attempt == job.attempt:
                job.tokens_out = p.tokens_out
```

### 10. Data flow (this draft)

```text
Register  ─┐
Heartbeat ─┴─> Registry.nodes : dict[node_id, NodeRecord] ─┐
                                                           ├─> Scheduler.pick(JobAssign) -> NodeRecord | None
JobAssign ─────> Scheduler.submit -> jobs : dict[job_id, JobRecord]
                                                           │
Scheduler.assign(job_id, node_id) ─────────────────────────┘  (writes job.node_id AND node.jobs)
JobResult ─────> Scheduler.on_result  (state -> done/failed/cancelled, release node)
missed beats ──> Registry.sweep -> Scheduler.on_node_dead  (jobs -> reassigned -> queued, attempt+1)
```

### 11. Out of scope for this draft

- Network/IPC transport and ports (Scheduler `:7000`, NodeWatch `:7100`) — receive messages over IPC later; today callers pass the dataclass messages directly.
- Worker threads around the blocking `Node.run()`.
- Retry policy after a `failed` attempt, and whether a late `done` (previous attempt) may be used — both are open questions listed in [documentation/cluster_messages.md](../documentation/cluster_messages.md).
- Slot counts (`busy` is approximated from `status` + `len(node.jobs)`).

### 12. References

- [cluster/messages.py](../cluster/messages.py) — `Register`, `Heartbeat`, `JobAssign`, `JobResult`, `JobState`, `TRANSITIONS`, `check_transition`, `Node` protocol.
- [documentation/cluster_messages.md](../documentation/cluster_messages.md) — who sends what, field tables, job lifecycle, rules, open questions.
- [documentation/devlogs/dev8.md](../documentation/devlogs/dev8.md) — `cluster/registry.py` and `cluster/scheduler.py` next steps (`pick()`, job table, `on_node_dead()`, `classify_health()`).
- [cluster/fake_node.py](../cluster/fake_node.py) and [tests/test_fake_node.py](../tests/test_fake_node.py) — a `Node` that can run slow, fail, be cancelled, or go silent, for testing the Scheduler without a model.
- [documentation/devlogs/nodestart.md](../documentation/devlogs/nodestart.md) — what a node is (node.toml + Podman + llama-server + NodeWatch).