# Scrappy DevLog 7 — Cluster Message Formats

## Overview

Step 0 of the Cluster: the shared data formats. Before anyone writes NodeWatch, Scheduler or Workplace code, the messages between them are written down and checked in code, so the three can be built separately and still fit. This expands the draft JSON from the Architecture Outline into seven messages, a job lifecycle and a node interface.

---

## Architecture

client → main.py → router → route document → **Task** → Cluster.submit() → Scheduler ⇄ nodes → response

Scheduler ← **Register**, **Heartbeat** ← NodeWatch (every node)
Scheduler → **JobAssign**, **Cancel**, **Teardown** → node
Scheduler ← **JobResult** ← node

---

## Components

### cluster/messages.py *
New. One dataclass per message. `to_dict()`/`to_json()` build plain JSON, and `parse()`/`validate()`/`loads()` check a message and rebuild it. The file also defines the job states with their allowed transitions (`check_transition()`) and the `Node` protocol (`health()`, `run()`, `cancel()`). Standard library only.

### cluster/__init__.py *
New. Makes `cluster` a package.

### tests/test_cluster_messages.py *
New. 79 offline tests (107 in the suite, plus the skipped real-model floor).

### documentation/cluster_messages.md *
New. The contract for the team: who sends what, fields tables, rules, job lifecycle and open questions.

### documentation/route_format.md *
Now points to the Task message for how the query travels with the route.

### README.md *
Status and layout mention the message formats.

---

## Current Behavior

- Every message carries `v` (1), `ts` (ISO-8601 UTC) and `type`. A wrong version, a non-UTC time, NaN, or `true` where a number belongs is rejected, and the error says which field is wrong.
- Fields a reader doesn't know are ignored, so new optional fields don't need a version bump.
- Additions to the outline draft:
  - Heartbeat: `progress` (job, attempt and tokens so far).
  - JobAssign: `step`.
  - JobResult: a `cancelled` status, plus `ttft_ms` and `prompt_ms`.
  - A new Cancel message.
- `model` in JobAssign is now an alias, not a real model name.
- Task carries the route document unchanged. `cluster/messages.py` checks the parts Cluster reads without importing `router/`. A test confirms that every route `make_route` builds is accepted.
- Job lifecycle: queued → assigned → running → done / failed / cancelled, with reassigned ending an attempt so the job starts again as attempt + 1. The Scheduler makes every transition except creating jobs, which is Cluster's.
- Nothing sends these messages yet. Routing is unchanged, since no router code was touched.

---

## Known Limitations

- There is no transport yet: no HTTP, no ports bound. The formats are checked in memory only.
- The semantics haven't been reviewed by Sahaanaa or Andrew: CPU percent of budget, the rejoin flow, and dropping late results.
- Heartbeat `jobs` and `progress` carry overlapping information. The validator makes sure they agree, but it is redundancy.
- `Node.cancel(job_id)` doesn't take the attempt, while the Cancel message does.
- There's no slot count, so "busy" depends on what each node decides.

---

## Implementation Notes

- **`type` field.** Added to every message, beyond the outline draft. One port receives several message types, and logs and the dashboard need to tell them apart.
- **Status vs health.** A node reports `status` (ok, busy, draining). The Scheduler decides health (ok, suspect, dead) through `classify_health()`. The validator rejects `dead` or `suspect` as a node status, because a node that has gone silent can't say it is dead. A slow node says `busy`, and its rising `tokens_out` shows it is still working.
- **Attempts.** `job_id` stays the same across attempts. Heartbeat progress and every JobResult name the attempt, so a node that comes back after its job was reassigned can't finish that job a second time.
- **Hardware means budget.** `cpu_cores` and `ram_mb` in Register are the node's Podman fence, not the host's totals, because a node is a fenced budget. `cpu_cores` can be fractional.
- **Rejoin.** A heartbeat from a node the Scheduler doesn't know, or has torn down, gets a Teardown back. The node drops its stale jobs and registers again, and seq restarts at 1. This covers both a reconnected cable and a Scheduler restart.
- **The doc is tested.** Every JSON example in `cluster_messages.md` is parsed by the validator in a test, so the doc can't drift from the code.
- **Boundary test.** A test parses every file in `cluster/` and fails if one imports `router`.

---

## Next Steps

- Review `cluster_messages.md` with Sahaanaa (Heartbeat, Register, CPU percent) and Andrew (lifecycle, late results, retries), and settle the open questions.
- After approval: `cluster/node.py` (FakeNode), `cluster/registry.py`, `cluster/scheduler.py`, and `cluster/cluster.py` with `submit()` replacing `run_route()`. Then an end-to-end failover test with FakeNodes.
- Pick the transport (open question 1) before NodeWatch starts sending.

---

## Thoughts

The demo's hardest moment is a visitor pulling a cable mid-answer, and most of these fields exist for it. `seq` shows missed beats, `progress` separates slow from stuck, `attempt` keeps the old node from finishing twice, and Teardown is how it rejoins. Getting those into the format now is much cheaper than adding them after three people have built against a smaller one.
