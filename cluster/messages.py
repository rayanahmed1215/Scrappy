# SPDX-License-Identifier: AGPL-3.0-only
"""The messages that move inside Cluster, and a validator for them.

Task (into Cluster.submit), Register and Heartbeat (NodeWatch -> Scheduler),
JobAssign, Cancel and Teardown (Scheduler -> node), JobResult (node -> Scheduler).
Every message is plain JSON with "v", "ts" and "type". See documentation/cluster_messages.md.

    msg = Heartbeat(node_id="node-1", seq=1, status="ok", usage=Usage(...), ...)
    data = msg.to_dict()          # plain JSON, ready for the network
    same = parse(data)            # checks it and builds a Heartbeat again

Standard library only, so NodeWatch tooling, the Scheduler and tests can all use it.
"""

from __future__ import annotations

import json
import math
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal, Protocol, runtime_checkable

VERSION = 1  # bump when a field is removed, renamed or changes meaning
ROUTE_VERSION = 1  # the route document's own version (documentation/route_format.md)

NodeReportedStatus = Literal["ok", "busy", "draining"]
ResultStatus = Literal["done", "failed", "cancelled"]
JobState = Literal["queued", "assigned", "running", "done", "failed", "cancelled", "reassigned"]

NODE_STATUSES = ("ok", "busy", "draining")
RESULT_STATUSES = ("done", "failed", "cancelled")
JOB_STATES = ("queued", "assigned", "running", "done", "failed", "cancelled", "reassigned")

# Which state an attempt may move to next. done, failed, cancelled and reassigned end an attempt;
# after reassigned the job starts again at queued as attempt + 1.
TRANSITIONS: dict[str, tuple[str, ...]] = {
    "queued": ("assigned", "cancelled"),
    "assigned": ("running", "done", "failed", "cancelled", "reassigned"),
    "running": ("done", "failed", "cancelled", "reassigned"),
    "done": (),
    "failed": (),
    "cancelled": (),
    "reassigned": (),
}


def now_ts() -> str:
    """The current time as ISO-8601 UTC with milliseconds, e.g. 2026-12-12T18:03:11.402Z."""
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def check_transition(old: str, new: str) -> None:
    """Raise ValueError if a job attempt can't move from old to new."""
    if old not in TRANSITIONS:
        raise ValueError(f"unknown job state {old!r}")
    if new not in TRANSITIONS[old]:
        allowed = ", ".join(TRANSITIONS[old]) or "nothing (it is final)"
        raise ValueError(f"a job can't go from {old!r} to {new!r}; from {old!r} it can go to {allowed}")


# ---------------------------------------------------------------- field checks
# Each raises ValueError naming the message and field, so a bad message says what is wrong.

def _get(d: dict, key: str, where: str) -> Any:
    if key not in d:
        raise ValueError(f"{where} needs {key!r}")
    return d[key]


def _obj(d: dict, key: str, where: str) -> dict:
    value = _get(d, key, where)
    if not isinstance(value, dict):
        raise ValueError(f"{where} {key!r} must be an object")
    return value


def _str(d: dict, key: str, where: str, *, empty: bool = False, null: bool = False) -> str | None:
    value = _get(d, key, where)
    if value is None and null:
        return None
    if not isinstance(value, str) or (not empty and not value):
        kind = "a string" if empty else "a non-empty string"
        raise ValueError(f"{where} {key!r} must be {kind}" + (" or null" if null else ""))
    return value


def _int(d: dict, key: str, where: str, *, minimum: int = 0, null: bool = False) -> int | None:
    value = _get(d, key, where)
    if value is None and null:
        return None
    # bool is a subclass of int in Python; true is not a count
    if not isinstance(value, int) or isinstance(value, bool) or value < minimum:
        raise ValueError(f"{where} {key!r} must be an integer >= {minimum}" + (" or null" if null else ""))
    return value


def _num(d: dict, key: str, where: str, *, positive: bool = False, null: bool = False) -> float | None:
    value = _get(d, key, where)
    if value is None and null:
        return None
    ok = (isinstance(value, (int, float)) and not isinstance(value, bool)
          and math.isfinite(value) and (value > 0 if positive else value >= 0))
    if not ok:
        bound = "> 0" if positive else ">= 0"
        raise ValueError(f"{where} {key!r} must be a number {bound}" + (" or null" if null else ""))
    return value


def _choice(d: dict, key: str, where: str, choices: tuple[str, ...]) -> str:
    value = _get(d, key, where)
    if value not in choices:
        raise ValueError(f"{where} {key!r} must be one of {', '.join(choices)}, not {value!r}")
    return value


def _names(d: dict, key: str, where: str) -> list[str]:
    """A list of distinct non-empty strings (job ids, model aliases). May be empty."""
    value = _get(d, key, where)
    if not isinstance(value, list) or not all(isinstance(v, str) and v for v in value):
        raise ValueError(f"{where} {key!r} must be a list of non-empty strings")
    if len(set(value)) != len(value):
        raise ValueError(f"{where} {key!r} has a repeated entry")
    return value


def _ts(d: dict, where: str) -> str:
    value = _str(d, "ts", where)
    try:
        when = datetime.fromisoformat(value)
    except ValueError:
        raise ValueError(f"{where} 'ts' must be an ISO-8601 time, not {value!r}") from None
    if when.utcoffset() is None or when.utcoffset().total_seconds() != 0:
        raise ValueError(f"{where} 'ts' must be in UTC (end with Z or +00:00), not {value!r}")
    return value


def _addr(d: dict, where: str) -> str:
    value = _str(d, "addr", where)
    host, sep, port = value.rpartition(":")
    if not sep or not host or not port.isdigit() or not 1 <= int(port) <= 65535:
        raise ValueError(f"{where} 'addr' must be host:port, not {value!r}")
    return value


def _route(d: dict, where: str) -> dict:
    """Check the parts of a route document Cluster reads. Cluster can't import router/, so this
    repeats the checks it relies on instead of calling router.route.validate_route()."""
    route = _obj(d, "route", where)
    where = f"{where} route"
    if route.get("version") != ROUTE_VERSION or isinstance(route.get("version"), bool):
        raise ValueError(f"{where} version {route.get('version')!r} is not {ROUTE_VERSION}")
    _str(route, "route", where)
    steps = _get(route, "steps", where)
    if not isinstance(steps, list) or not steps:
        raise ValueError(f"{where} needs a non-empty list of 'steps'")
    seen = set()
    for i, step in enumerate(steps):
        at = f"{where} step {i}"
        if not isinstance(step, dict):
            raise ValueError(f"{at} must be an object")
        name = _str(step, "name", at)
        _str(step, "model", at)
        if not isinstance(_get(step, "uses_previous", at), bool):
            raise ValueError(f"{at} 'uses_previous' must be true or false")
        if i == 0 and step["uses_previous"]:
            raise ValueError(f"{at}: the first step has no previous step to use")
        if name in seen:
            raise ValueError(f"{where} repeats the step name {name!r}")
        seen.add(name)
    _str(_obj(route, "decision", where), "reason", f"{where} decision")
    return route


# ---------------------------------------------------------------- messages

@dataclass(kw_only=True)
class Message:
    """Fields every message carries. Subclasses set TYPE."""

    TYPE = ""
    ts: str = field(default_factory=now_ts)
    v: int = VERSION

    def to_dict(self) -> dict:
        """Plain JSON: {"v", "ts", "type", ...fields}."""
        body = asdict(self)
        return {"v": body.pop("v"), "ts": body.pop("ts"), "type": self.TYPE, **body}

    def to_json(self) -> str:
        return json.dumps(self.to_dict(), allow_nan=False)


@dataclass(kw_only=True)
class Task(Message):
    """What Cluster.submit() receives: a route document plus the query it is for."""

    TYPE = "task"
    query_id: str
    query: str
    route: dict


@dataclass(kw_only=True)
class Hardware:
    """A node's budget (its Podman fence), not the whole host."""

    cpu_cores: float
    ram_mb: int
    gpu: str | None
    vram_mb: int
    arch: str


@dataclass(kw_only=True)
class Register(Message):
    """NodeWatch -> Scheduler, when the node starts and whenever it rejoins."""

    TYPE = "register"
    node_id: str
    addr: str
    hardware: Hardware
    models: list[str]


@dataclass(kw_only=True)
class Usage:
    cpu_pct: float  # percent of the node's CPU budget
    ram_used_mb: int
    vram_used_mb: int


@dataclass(kw_only=True)
class Progress:
    job_id: str
    attempt: int
    tokens_out: int


@dataclass(kw_only=True)
class Heartbeat(Message):
    """NodeWatch -> Scheduler, at least every 5 s. status is what the node says, not its health."""

    TYPE = "heartbeat"
    node_id: str
    seq: int
    status: NodeReportedStatus
    usage: Usage
    jobs: list[str]
    models: list[str]
    progress: list[Progress]


@dataclass(kw_only=True)
class JobAssign(Message):
    """Scheduler -> node: one route step, one attempt."""

    TYPE = "job_assign"
    job_id: str
    query_id: str
    step: str
    model: str
    prompt: str
    params: dict
    attempt: int


@dataclass(kw_only=True)
class Metrics:
    latency_ms: float
    tokens_in: int | None
    tokens_out: int | None
    ttft_ms: float | None
    prompt_ms: float | None


@dataclass(kw_only=True)
class JobResult(Message):
    """node -> Scheduler, when an attempt ends."""

    TYPE = "job_result"
    job_id: str
    node_id: str
    attempt: int
    status: ResultStatus
    output: str | None
    error: str | None
    metrics: Metrics


@dataclass(kw_only=True)
class Cancel(Message):
    """Scheduler -> node: stop one attempt. Safe to send twice."""

    TYPE = "cancel"
    job_id: str
    attempt: int
    reason: str


@dataclass(kw_only=True)
class Teardown(Message):
    """Scheduler -> node: leave the cluster. The node drops its jobs and registers again to rejoin."""

    TYPE = "teardown"
    node_id: str
    reason: str


# NodeStatus and Result are the names the plan uses for what health() and run() return.
NodeStatus = Heartbeat
Result = JobResult


@runtime_checkable
class Node(Protocol):
    """What the Scheduler needs from a node, real or fake."""

    def health(self) -> Heartbeat:
        """The node's latest status."""
        ...

    def run(self, job: JobAssign) -> JobResult:
        """Run one attempt and block until it ends (done, failed or cancelled)."""
        ...

    def cancel(self, job_id: str) -> None:
        """Stop that job's attempt; run() then returns a cancelled result. Safe to call twice."""
        ...


# ---------------------------------------------------------------- parse and validate
# Each builder checks one message's own fields and returns it. Unknown fields are ignored.

def _task(d: dict, w: str) -> Task:
    return Task(query_id=_str(d, "query_id", w), query=_str(d, "query", w, empty=True),
                route=_route(d, w), ts=d["ts"])


def _register(d: dict, w: str) -> Register:
    hw = _obj(d, "hardware", w)
    at = f"{w} hardware"
    hardware = Hardware(cpu_cores=_num(hw, "cpu_cores", at, positive=True),
                        ram_mb=_int(hw, "ram_mb", at, minimum=1),
                        gpu=_str(hw, "gpu", at, null=True),
                        vram_mb=_int(hw, "vram_mb", at),
                        arch=_str(hw, "arch", at))
    if hardware.gpu is None and hardware.vram_mb != 0:
        raise ValueError(f"{at} 'vram_mb' must be 0 when 'gpu' is null")
    return Register(node_id=_str(d, "node_id", w), addr=_addr(d, w), hardware=hardware,
                    models=_names(d, "models", w), ts=d["ts"])


def _heartbeat(d: dict, w: str) -> Heartbeat:
    u = _obj(d, "usage", w)
    at = f"{w} usage"
    usage = Usage(cpu_pct=_num(u, "cpu_pct", at), ram_used_mb=_int(u, "ram_used_mb", at),
                  vram_used_mb=_int(u, "vram_used_mb", at))
    jobs = _names(d, "jobs", w)
    raw = _get(d, "progress", w)
    if not isinstance(raw, list):
        raise ValueError(f"{w} 'progress' must be a list")
    progress = []
    for i, p in enumerate(raw):
        at = f"{w} progress {i}"
        if not isinstance(p, dict):
            raise ValueError(f"{at} must be an object")
        progress.append(Progress(job_id=_str(p, "job_id", at), attempt=_int(p, "attempt", at, minimum=1),
                                 tokens_out=_int(p, "tokens_out", at)))
    reported = [p.job_id for p in progress]
    if sorted(reported) != sorted(jobs):
        raise ValueError(f"{w} 'progress' needs exactly one entry per job in 'jobs' "
                         f"(jobs {sorted(jobs)}, progress {sorted(reported)})")
    return Heartbeat(node_id=_str(d, "node_id", w), seq=_int(d, "seq", w, minimum=1),
                     status=_choice(d, "status", w, NODE_STATUSES), usage=usage, jobs=jobs,
                     models=_names(d, "models", w), progress=progress, ts=d["ts"])


def _job_assign(d: dict, w: str) -> JobAssign:
    params = _obj(d, "params", w)
    at = f"{w} params"
    if "max_tokens" in params:
        _int(params, "max_tokens", at, minimum=1)
    if "temperature" in params:
        _num(params, "temperature", at)
    return JobAssign(job_id=_str(d, "job_id", w), query_id=_str(d, "query_id", w), step=_str(d, "step", w),
                     model=_str(d, "model", w), prompt=_str(d, "prompt", w, empty=True), params=params,
                     attempt=_int(d, "attempt", w, minimum=1), ts=d["ts"])


def _job_result(d: dict, w: str) -> JobResult:
    m = _obj(d, "metrics", w)
    at = f"{w} metrics"
    metrics = Metrics(latency_ms=_num(m, "latency_ms", at),
                      tokens_in=_int(m, "tokens_in", at, null=True),
                      tokens_out=_int(m, "tokens_out", at, null=True),
                      ttft_ms=_num(m, "ttft_ms", at, null=True),
                      prompt_ms=_num(m, "prompt_ms", at, null=True))
    status = _choice(d, "status", w, RESULT_STATUSES)
    output = _str(d, "output", w, empty=True, null=True)
    error = _str(d, "error", w, null=True)
    if status == "done":
        if output is None:
            raise ValueError(f"{w} with status 'done' needs a string 'output'")
        if error is not None:
            raise ValueError(f"{w} with status 'done' must have 'error' null")
        missing = [k for k in ("tokens_in", "tokens_out", "prompt_ms") if getattr(metrics, k) is None]
        if missing:
            raise ValueError(f"{w} with status 'done' needs metrics {', '.join(missing)}")
        if metrics.ttft_ms is None and metrics.tokens_out > 0:
            raise ValueError(f"{w} generated tokens, so metrics 'ttft_ms' can't be null")
    if status == "failed" and error is None:
        raise ValueError(f"{w} with status 'failed' needs an 'error' saying why")
    return JobResult(job_id=_str(d, "job_id", w), node_id=_str(d, "node_id", w),
                     attempt=_int(d, "attempt", w, minimum=1), status=status, output=output,
                     error=error, metrics=metrics, ts=d["ts"])


def _cancel(d: dict, w: str) -> Cancel:
    return Cancel(job_id=_str(d, "job_id", w), attempt=_int(d, "attempt", w, minimum=1),
                  reason=_str(d, "reason", w), ts=d["ts"])


def _teardown(d: dict, w: str) -> Teardown:
    return Teardown(node_id=_str(d, "node_id", w), reason=_str(d, "reason", w), ts=d["ts"])


_BUILDERS = {
    "task": _task, "register": _register, "heartbeat": _heartbeat, "job_assign": _job_assign,
    "job_result": _job_result, "cancel": _cancel, "teardown": _teardown,
}
TYPES = tuple(_BUILDERS)


def parse(data: dict, expect: str | None = None) -> Message:
    """Check a message and build its typed form. Raises ValueError with the reason if it is wrong.

    expect: the type the caller is waiting for (e.g. "heartbeat"); anything else is rejected.
    Fields the reader doesn't know are ignored, so newer senders still work.
    """
    if not isinstance(data, dict):
        raise ValueError("a message must be a JSON object")
    kind = data.get("type")
    if kind not in _BUILDERS:
        raise ValueError(f"unknown message type {kind!r}; known types: {', '.join(TYPES)}")
    if expect is not None and kind != expect:
        raise ValueError(f"expected a {expect!r} message, got {kind!r}")
    where = kind
    if data.get("v") != VERSION or isinstance(data.get("v"), bool):  # true == 1 in Python
        raise ValueError(f"{where} version {data.get('v')!r} is not {VERSION}")
    _ts(data, where)
    try:
        json.dumps(data, allow_nan=False)  # must survive the network: plain JSON, no NaN
    except (TypeError, ValueError) as e:
        raise ValueError(f"{where} is not plain JSON: {e}") from None
    return _BUILDERS[kind](data, where)


def validate(data: dict, expect: str | None = None) -> None:
    """Raise ValueError (with the reason) if a message doesn't follow the format."""
    parse(data, expect)


def loads(text: str, expect: str | None = None) -> Message:
    """Parse a message from JSON text."""
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise ValueError(f"a message must be JSON: {e}") from None
    return parse(data, expect)
