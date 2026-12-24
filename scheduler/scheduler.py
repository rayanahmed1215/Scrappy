# scheduler/scheduler.py
from __future__ import annotations

import time
from dataclasses import dataclass

from cluster.messages import JobAssign, JobResult, JobState, check_transition

from scheduler.registry import Health, NodeRecord, Registry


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

    def submit(self, job: JobAssign) -> JobRecord: ...          # make a "queued" record (idempotent)*
    def pick(self, job: JobAssign) -> NodeRecord | None: ...    # choose a node (�5)
    def assign(self, job_id: str, node_id: str) -> None: ...    # queued -> assigned, link both sides
    def on_heartbeat(self, hb: Heartbeat, now=None) -> None: ...# update node; assigned -> running*
    def on_result(self, res: JobResult) -> None: ...            # running -> done/failed/cancelled
    def on_node_dead(self, node_id: str) -> list[str]: ...      # reassign that node's jobs
    def release(self, job_id: str) -> None: ...                 # drop job from its node's set
    def sweep(self, now=None) -> None: ...                      # registry.sweep + on_node_dead*

# Essential Scheduler functionality. Based on 'task' recieved from Router, check the status of each node annd choose one best node for each task.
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


def _set_state(self, job: JobRecord, new: JobState) -> None:
    check_transition(job.state, new)   # raises ValueError on an illegal move
    job.state = new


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


for job_id in hb.jobs:
    job = self.jobs.get(job_id)
    if job is not None and job.state == "assigned" and job.node_id == hb.node_id:
        self._set_state(job, "running")
    if job is not None:
        for p in hb.progress:                 # one Progress per job in hb.jobs
            if p.job_id == job_id and p.attempt == job.attempt:
                job.tokens_out = p.tokens_out



