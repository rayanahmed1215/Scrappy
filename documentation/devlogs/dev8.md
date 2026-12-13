# Scrappy DevLog 8 — FakeNode

## Overview

Added FakeNode: a node with no model behind it, which speaks the Step 0 message formats. The registry, Scheduler and `Cluster.submit()` can now be built and tested against nodes that do exactly what a test says: run slowly, fail, get cancelled, or go silent mid-answer like a pulled cable. That way the demo's failover can be tested long before three laptops are on a switch.

---

## Architecture

Scheduler (next) → `Node` protocol → **FakeNode** (tests) / real node over the network (later)

FakeNode → Register, Heartbeat, JobResult (all pass `messages.validate()`)

---

## Components

### cluster/fake_node.py *
New.
- **`FakeNode`** implements `health()`, `run()` and `cancel()`, plus `register()`.
- **Its controls** are `go_silent()`, `come_back()` and `fail_next()`, and the settings `tokens_per_sec`, `prompt_ms`, `output_tokens` and `slots`.
- **`NodeUnreachable`** is what a silent node raises.
- **Two clocks:** `ManualClock` for tests and `RealClock(speed=…)` for demos.

### tests/test_fake_node.py *
New. 24 offline tests, which run in about 0.15 s. That's 131 in the suite, plus the skipped real-model floor.

### README.md *
The layout line mentions `fake_node.py`.

`cluster/messages.py` and `documentation/cluster_messages.md` are unchanged.

---

## Current Behavior

- **Running a job.**
  - `run()` blocks for `prompt_ms` plus `tokens / tokens_per_sec` of clock time. The token count is `output_tokens`, capped by the job's `params.max_tokens`.
  - Metrics follow from the settings: `ttft_ms` is `prompt_ms` plus one token, `latency_ms` runs from the start until the result is sent, and `tokens_in` assumes about 4 characters per token.
  - The output echoes the model, node, step and prompt, like `run_route()` does.
- **Heartbeats during a job.** Status is `busy` while all slots are in use, and `ok` otherwise. Each running job is listed with its attempt, and `tokens_out` grows with the clock.
- **Cancelling.** `cancel(job_id)` from any thread makes a running `run()` return `cancelled` with the same attempt and the tokens generated so far. Calling it twice, for an unknown job, or after the job has finished does nothing.
- **Failures that return at once.**
  - `fail_next()`: the next `run()` returns `failed` with the error it was given.
  - A model the node doesn't have fails with the reason.
  - So does a job sent when no slot is free.
- **Going silent.** `go_silent()` makes `health()` raise `NodeUnreachable`, and `run()` refuses new jobs the same way. A job that is already running keeps generating, but its result is held until `come_back()`. That's the late result the contract says the Scheduler must drop.
- **Heartbeat numbering.** `seq` only goes up. A beat lost while silent still uses a number, so the Scheduler sees a gap after `come_back()`. `register()` starts seq over at 1, as the contract says.

---

## Known Limitations

- FakeNode doesn't handle Teardown yet, so the rejoin flow (Teardown, then a new Register) can't be tested end to end until the registry exists.
- `status` is never `draining`.
- Usage numbers are fixed guesses: 3% CPU when idle, 95% when busy, and RAM as 512 MB plus 1 GB per job. They exist so the dashboard has something that moves, not to model a laptop.
- A `cancel()` sent while the node is silent still stops the job. A real node wouldn't get it. It's a fake-only shortcut so tests never leave a thread stuck.
- `cancel(job_id)` can't tell attempts apart (open question 9). A node runs one attempt per `job_id`, so that is safe for now.

---

## Implementation Notes

- **Silence raises an exception.** It doesn't return an empty answer. A pulled cable looks like a failed network call, and the `Node` protocol promises a Heartbeat, so `health()` raises `NodeUnreachable`, which is a `ConnectionError`. The registry should count any exception from `health()` as a missed beat. That way the fake and a real HTTP node fail the same way.
- **Results are held while silent.** `run()` doesn't raise when the cable is pulled mid-job. Over a real network, an open request just hangs, and the node finds out nothing. If `run()` failed at once, the Scheduler could skip noticing missed heartbeats, which is exactly what the demo needs to show. Holding the result makes failover depend on the heartbeat path.
- **Clocks.** Every wait goes through the clock. `ManualClock` only moves on `advance()`, and a waiting thread re-checks it every 1 ms of real time, so tests are exact and fast. `RealClock(speed=200)` runs a 2.2 s job in about 11 ms while reporting 2.2 s metrics.
- **Thread safety.** One `threading.Condition` guards all state. `run()` waits on it, and `cancel()`, `go_silent()` and `come_back()` notify it.
- **Float slack.** `0.2 + 0.5` seconds isn't exactly `0.7`, so token counts and the end-of-job check allow 1e-9 s of slack. Without it, 5 tokens would come out as 4.
- **Flakiness check.** The FakeNode tests passed 50 runs in a row.

---

## Next Steps

- `cluster/registry.py`: store Register and Heartbeat, track last-seen and seq gaps, and add the `classify_health()` plug-in (default: ok until a fixed number of beats are missed, a placeholder for Sahaanaa's spring work).
- Teach FakeNode to accept a Teardown, so the rejoin flow can be tested.
- `cluster/scheduler.py`: `pick()` (alive, has the model, least loaded), the job table and `on_node_dead()`. Then `cluster/cluster.py` and the FakeNode failover test.

---

## Thoughts

The deciding question for FakeNode was what a pulled cable looks like from the Scheduler's side. If the fake fails loudly and at once, the failover test proves less than it seems to. With a held result, the only way the Scheduler can find out is the way it will on the real switch: heartbeats stop.
