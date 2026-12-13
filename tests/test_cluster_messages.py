# SPDX-License-Identifier: AGPL-3.0-only
"""Offline tests for the Cluster message formats (cluster/messages.py).

Run from the repo root:  python -m pytest tests/test_cluster_messages.py
"""

import ast
import copy
import json
import re
from pathlib import Path

import pytest

from cluster import messages as m
from router.route import load_routes, make_route  # tests may use both sides; cluster/ may not

ROOT = Path(__file__).resolve().parent.parent
DOC = ROOT / "documentation" / "cluster_messages.md"
TS = "2026-12-12T18:03:11.402Z"

ROUTE = {
    "version": 1,
    "route": "refine",
    "steps": [
        {"name": "draft", "model": "talk", "uses_previous": False},
        {"name": "improve", "model": "refine", "uses_previous": True},
    ],
    "decision": {"source": "router", "reason": "refine ahead of talk by 0.11"},
}

# One valid example of every message type, as it would arrive over the network.
GOOD = {
    "task": {"v": 1, "ts": TS, "type": "task", "query_id": "q-8f3a", "query": "Write an essay", "route": ROUTE},
    "register": {
        "v": 1, "ts": TS, "type": "register", "node_id": "node-1", "addr": "10.88.0.11:7100",
        "hardware": {"cpu_cores": 4, "ram_mb": 8192, "gpu": None, "vram_mb": 0, "arch": "x86_64"},
        "models": ["talk", "code"],
    },
    "heartbeat": {
        "v": 1, "ts": TS, "type": "heartbeat", "node_id": "node-1", "seq": 1042, "status": "busy",
        "usage": {"cpu_pct": 37.5, "ram_used_mb": 5120, "vram_used_mb": 0},
        "jobs": ["j-21"], "models": ["talk"],
        "progress": [{"job_id": "j-21", "attempt": 1, "tokens_out": 48}],
    },
    "job_assign": {
        "v": 1, "ts": TS, "type": "job_assign", "job_id": "j-21", "query_id": "q-8f3a", "step": "draft",
        "model": "talk", "prompt": "Write an essay", "params": {"max_tokens": 256, "temperature": 0.7},
        "attempt": 1,
    },
    "job_result": {
        "v": 1, "ts": TS, "type": "job_result", "job_id": "j-21", "node_id": "node-1", "attempt": 1,
        "status": "done", "output": "Climate policy is ...", "error": None,
        "metrics": {"latency_ms": 1840, "tokens_in": 212, "tokens_out": 96, "ttft_ms": 310, "prompt_ms": 280},
    },
    "cancel": {"v": 1, "ts": TS, "type": "cancel", "job_id": "j-21", "attempt": 1, "reason": "reassigned"},
    "teardown": {"v": 1, "ts": TS, "type": "teardown", "node_id": "node-1", "reason": "missed_heartbeats"},
}


def good(kind: str) -> dict:
    return copy.deepcopy(GOOD[kind])


def rejects(data: dict, words: str) -> None:
    """The validator must refuse data, and its reason must mention words."""
    with pytest.raises(ValueError, match=words):
        m.validate(data)


# ---------------------------------------------------------------- every message

def test_every_type_has_an_example():
    assert set(GOOD) == set(m.TYPES)


@pytest.mark.parametrize("kind", sorted(GOOD))
def test_round_trip(kind):
    """dict -> typed message -> dict -> JSON -> typed message gives back the same thing."""
    msg = m.parse(good(kind))
    assert type(msg).TYPE == kind
    assert msg.to_dict() == GOOD[kind]
    assert m.loads(msg.to_json()) == msg


@pytest.mark.parametrize("kind", sorted(GOOD))
def test_unknown_fields_are_ignored(kind):
    data = good(kind)
    data["added_in_a_later_version"] = {"anything": True}
    assert m.parse(data).to_dict() == GOOD[kind]


@pytest.mark.parametrize("kind", sorted(GOOD))
def test_built_messages_are_valid(kind):
    """A message built in code (fresh ts, default v) passes the validator."""
    msg = m.parse(good(kind))
    fields = {k: v for k, v in msg.__dict__.items() if k not in ("ts", "v")}
    fresh = type(msg)(**fields)
    m.validate(fresh.to_dict(), expect=kind)


def test_now_ts_is_utc_with_z():
    ts = m.now_ts()
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{3}Z", ts)


@pytest.mark.parametrize("v", [None, 0, 2, "1", True])
def test_wrong_version_is_rejected(v):
    data = good("heartbeat")
    data["v"] = v
    rejects(data, "version")


def test_missing_version_is_rejected():
    data = good("cancel")
    del data["v"]
    rejects(data, "version")


@pytest.mark.parametrize("ts", ["2026-12-12T18:03:11", "2026-12-12T13:03:11-05:00", "yesterday", "", 1765562591])
def test_ts_must_be_utc_iso(ts):
    data = good("teardown")
    data["ts"] = ts
    rejects(data, "ts")


def test_ts_accepts_plus_zero_offset():
    data = good("teardown")
    data["ts"] = "2026-12-12T18:03:11+00:00"
    m.validate(data)


def test_unknown_or_unexpected_type_is_rejected():
    rejects({**good("cancel"), "type": "shout"}, "unknown message type")
    with pytest.raises(ValueError, match="expected a 'heartbeat'"):
        m.parse(good("register"), expect="heartbeat")


def test_not_json_is_rejected():
    with pytest.raises(ValueError, match="JSON"):
        m.loads("{not json")
    rejects([], "JSON object")
    data = good("heartbeat")
    data["usage"]["cpu_pct"] = float("nan")
    rejects(data, "plain JSON")


def test_bool_is_not_an_integer():
    data = good("cancel")
    data["attempt"] = True
    rejects(data, "attempt")


# ---------------------------------------------------------------- Task

def test_task_accepts_every_route_the_router_makes():
    """The contract: whatever make_route builds, Cluster accepts as is."""
    for name in load_routes():
        route = make_route(name, reason="test", source="rule")
        m.validate({"v": 1, "ts": TS, "type": "task", "query_id": "q-1", "query": "hi", "route": route})


@pytest.mark.parametrize("change, words", [
    (lambda r: r.update(version=2), "route version"),
    (lambda r: r.update(version=True), "route version"),
    (lambda r: r.update(steps=[]), "non-empty list of 'steps'"),
    (lambda r: r["steps"][0].update(uses_previous=True), "first step"),
    (lambda r: r["steps"][1].pop("uses_previous"), "uses_previous"),
    (lambda r: r["steps"][1].update(name="draft"), "repeats the step name"),
    (lambda r: r["steps"][0].update(model=""), "model"),
    (lambda r: r.pop("decision"), "decision"),
    (lambda r: r["decision"].pop("reason"), "reason"),
])
def test_task_rejects_bad_routes(change, words):
    data = good("task")
    change(data["route"])
    rejects(data, words)


# ---------------------------------------------------------------- Register

@pytest.mark.parametrize("addr", ["10.88.0.11", ":7100", "node-1:http", "10.88.0.11:0", "10.88.0.11:70000"])
def test_register_addr_needs_host_and_port(addr):
    data = good("register")
    data["addr"] = addr
    rejects(data, "addr")


def test_register_budget_can_be_fractional():
    data = good("register")
    data["hardware"]["cpu_cores"] = 1.5
    assert m.parse(data).hardware.cpu_cores == 1.5


def test_register_checks_hardware():
    data = good("register")
    data["hardware"]["cpu_cores"] = 0
    rejects(data, "cpu_cores")
    data = good("register")
    data["hardware"]["vram_mb"] = 2048
    rejects(data, "vram_mb' must be 0")
    data["hardware"]["gpu"] = "GTX 1050"
    m.validate(data)


def test_register_models_are_distinct():
    data = good("register")
    data["models"] = ["talk", "talk"]
    rejects(data, "repeated")
    data["models"] = []
    m.validate(data)  # a node with nothing loaded yet can still register


# ---------------------------------------------------------------- Heartbeat

def test_heartbeat_seq_starts_at_one():
    data = good("heartbeat")
    data["seq"] = 0
    rejects(data, "seq")


def test_heartbeat_status_is_what_the_node_says():
    data = good("heartbeat")
    for status in m.NODE_STATUSES:
        data["status"] = status
        m.validate(data)
    for status in ("dead", "suspect", "OK"):
        data["status"] = status  # health is the Scheduler's call, never the node's
        rejects(data, "status")


def test_heartbeat_progress_matches_jobs():
    data = good("heartbeat")
    data["progress"] = []
    rejects(data, "one entry per job")
    data = good("heartbeat")
    data["progress"].append({"job_id": "j-99", "attempt": 1, "tokens_out": 0})
    rejects(data, "one entry per job")
    data = good("heartbeat")
    data["jobs"], data["progress"] = [], []
    m.validate(data)  # an idle node


def test_heartbeat_usage_cannot_be_negative():
    data = good("heartbeat")
    data["usage"]["ram_used_mb"] = -1
    rejects(data, "ram_used_mb")


# ---------------------------------------------------------------- JobAssign

def test_job_assign_params():
    data = good("job_assign")
    data["params"] = {}
    m.validate(data)  # every key is optional; the node uses its defaults
    data["params"] = {"top_k": 40}
    assert m.parse(data).params == {"top_k": 40}  # unknown keys pass through
    data["params"] = {"max_tokens": 0}
    rejects(data, "max_tokens")
    data["params"] = {"temperature": -0.1}
    rejects(data, "temperature")


def test_job_assign_attempt_starts_at_one():
    data = good("job_assign")
    data["attempt"] = 0
    rejects(data, "attempt")


# ---------------------------------------------------------------- JobResult

def test_job_result_done_needs_output_and_metrics():
    data = good("job_result")
    data["output"] = None
    rejects(data, "needs a string 'output'")
    data = good("job_result")
    data["error"] = "oops"
    rejects(data, "'error' null")
    data = good("job_result")
    data["metrics"]["tokens_in"] = None
    rejects(data, "tokens_in")


def test_job_result_ttft_null_only_without_tokens():
    data = good("job_result")
    data["metrics"]["ttft_ms"] = None
    rejects(data, "ttft_ms")
    data["metrics"]["tokens_out"] = 0
    data["output"] = ""
    m.validate(data)


def test_job_result_failed_needs_a_reason():
    data = good("job_result")
    data.update(status="failed", output=None, error=None)
    data["metrics"] = {"latency_ms": 12, "tokens_in": None, "tokens_out": None, "ttft_ms": None, "prompt_ms": None}
    rejects(data, "needs an 'error'")
    data["error"] = "model 'talk' is not loaded"
    m.validate(data)


def test_job_result_cancelled_may_keep_partial_output():
    data = good("job_result")
    data.update(status="cancelled", output="Climate pol", error=None)
    data["metrics"].update(prompt_ms=None)
    m.validate(data)


def test_job_result_latency_is_always_measured():
    data = good("job_result")
    data["metrics"]["latency_ms"] = None
    rejects(data, "latency_ms")


# ---------------------------------------------------------------- Cancel, Teardown

def test_cancel_and_teardown_need_a_reason():
    rejects({**good("cancel"), "reason": ""}, "reason")
    rejects({**good("teardown"), "reason": None}, "reason")


# ---------------------------------------------------------------- job lifecycle

def test_happy_path_and_failover_path():
    for path in (["queued", "assigned", "running", "done"],
                 ["queued", "assigned", "running", "reassigned"],
                 ["queued", "assigned", "done"],  # the result beat the heartbeat
                 ["queued", "cancelled"]):
        for old, new in zip(path, path[1:]):
            m.check_transition(old, new)


@pytest.mark.parametrize("old, new", [
    ("done", "running"), ("reassigned", "assigned"), ("queued", "running"), ("running", "queued"),
    ("failed", "done"), ("queued", "reassigned"),
])
def test_impossible_transitions(old, new):
    with pytest.raises(ValueError, match="can't go from"):
        m.check_transition(old, new)


def test_every_state_is_covered():
    assert set(m.TRANSITIONS) == set(m.JOB_STATES)
    assert all(new in m.JOB_STATES for nexts in m.TRANSITIONS.values() for new in nexts)


# ---------------------------------------------------------------- Node interface

class TinyNode:
    """The smallest thing that satisfies the Node interface: it echoes the prompt."""

    def __init__(self):
        self.cancelled = set()

    def health(self):
        return m.parse(good("heartbeat"))

    def run(self, job):
        return m.JobResult(job_id=job.job_id, node_id="node-1", attempt=job.attempt, status="done",
                           output=job.prompt, error=None,
                           metrics=m.Metrics(latency_ms=1, tokens_in=1, tokens_out=1, ttft_ms=1, prompt_ms=0))

    def cancel(self, job_id):
        self.cancelled.add(job_id)


def test_a_node_satisfies_the_protocol():
    node = TinyNode()
    assert isinstance(node, m.Node)
    assert not isinstance(object(), m.Node)
    result = node.run(m.parse(good("job_assign")))
    m.validate(result.to_dict(), expect="job_result")
    m.validate(node.health().to_dict(), expect="heartbeat")


# ---------------------------------------------------------------- the doc and the boundary

def test_every_json_example_in_the_doc_is_valid():
    """Keeps documentation/cluster_messages.md and the code saying the same thing."""
    blocks = re.findall(r"```json\n(.*?)```", DOC.read_text(), re.S)
    examples = [json.loads(b) for b in blocks if '"..."' not in b]
    kinds = {e["type"] for e in examples}
    assert kinds == set(m.TYPES), f"doc is missing examples for {set(m.TYPES) - kinds}"
    for example in examples:
        m.validate(example)


def test_cluster_does_not_import_router():
    """Cluster and Router meet only through the route document."""
    for path in (ROOT / "cluster").rglob("*.py"):
        tree = ast.parse(path.read_text())
        for node in ast.walk(tree):
            names = ([a.name for a in node.names] if isinstance(node, ast.Import)
                     else [node.module or ""] if isinstance(node, ast.ImportFrom) else [])
            assert not any(n == "router" or n.startswith("router.") for n in names), f"{path} imports router"
