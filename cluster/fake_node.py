# SPDX-License-Identifier: AGPL-3.0-only
"""FakeNode: a node with no model behind it, for testing the Scheduler and Cluster.

It implements the Node protocol from cluster/messages.py and can be told to misbehave:

    node = FakeNode("node-1", models=["talk"], tokens_per_sec=12, prompt_ms=300, clock=ManualClock())
    node.register()      # its Register message
    node.health()        # a Heartbeat: busy with progress while run() is going
    node.run(job)        # blocks for prompt_ms + tokens / tokens_per_sec, returns a JobResult
    node.cancel("j-21")  # a running run() returns "cancelled"; unknown or repeated is a no-op
    node.go_silent()     # the cable is pulled: health() raises NodeUnreachable
    node.come_back()     # heartbeats resume, seq keeps counting up
    node.fail_next()     # the next run() returns "failed"

Time comes from a clock, so tests can move it by hand (ManualClock) and stay fast.
Every message it produces passes messages.validate().
"""

from __future__ import annotations

import threading
import time
from dataclasses import dataclass

from cluster.messages import (Hardware, Heartbeat, JobAssign, JobResult, Metrics, Progress,
                              Register, Usage)


class NodeUnreachable(ConnectionError):
    """The node can't be reached: what a pulled cable looks like to the caller.

    A ConnectionError, like a real network call that fails, so the Scheduler treats any
    exception from health() as a missed heartbeat instead of special-casing the fake.
    """


# ---------------------------------------------------------------- clocks

class RealClock:
    """Wall-clock time, optionally sped up. speed=10 makes a 5 s job take 0.5 s.

    now() and wait() are in simulated seconds, so metrics stay realistic at any speed.
    """

    def __init__(self, speed: float = 1.0):
        if speed <= 0:
            raise ValueError("speed must be > 0")
        self.speed = speed
        self._start = time.monotonic()

    def now(self) -> float:
        return (time.monotonic() - self._start) * self.speed

    def wait(self, cond: threading.Condition, seconds: float) -> None:
        """Wait on cond (held by the caller) for up to `seconds` simulated seconds, or until notified."""
        cond.wait(max(seconds, 0.0) / self.speed)


class ManualClock:
    """Time that only moves when a test calls advance(), so tests are fast and exact."""

    POLL = 0.001  # real seconds a waiter sleeps before checking the time again

    def __init__(self, start: float = 0.0):
        self._t = start
        self._lock = threading.Lock()

    def now(self) -> float:
        with self._lock:
            return self._t

    def advance(self, seconds: float) -> None:
        if seconds < 0:
            raise ValueError("time can't go backwards")
        with self._lock:
            self._t += seconds

    def wait(self, cond: threading.Condition, seconds: float) -> None:
        # Time can't pass by itself, so a short real sleep is enough: the caller re-checks
        # the clock and its own state after every wake.
        cond.wait(self.POLL)


# ---------------------------------------------------------------- the node

@dataclass
class _Running:
    """One attempt in progress. Times are clock seconds."""

    job: JobAssign
    started: float
    first_token_at: float   # when generation starts (after prompt processing)
    done_at: float
    target_tokens: int
    tokens_per_sec: float
    cancelled: bool = False

    def tokens_at(self, now: float) -> int:
        if now < self.first_token_at:
            return 0
        return min(self.target_tokens, int((now - self.first_token_at) * self.tokens_per_sec + _EPS))


_EPS = 1e-9  # float slack, so 0.2 s + 0.5 s at 10 tokens/s is 5 tokens, not 4.999...

DEFAULT_HARDWARE = Hardware(cpu_cores=4, ram_mb=8192, gpu=None, vram_mb=0, arch="x86_64")


class FakeNode:
    """A Node with no model. Thread-safe: cancel(), health() and the controls may be called from
    any thread while run() is going."""

    def __init__(self, node_id: str, models: list[str], *, hardware: Hardware = DEFAULT_HARDWARE,
                 addr: str = "127.0.0.1:7100", tokens_per_sec: float = 12.0, prompt_ms: float = 300.0,
                 output_tokens: int = 64, slots: int = 1, clock=None):
        """
        tokens_per_sec, prompt_ms: how fast it "generates". Read when each run() starts, so
            changing them affects the next job (set tokens_per_sec low for a slow but working node).
        output_tokens: tokens each job produces, capped by the job's params.max_tokens.
        slots: jobs it runs at once; status is "busy" when all are in use.
        clock: RealClock() by default; pass ManualClock() in tests.
        """
        if tokens_per_sec <= 0 or prompt_ms < 0 or output_tokens < 1 or slots < 1:
            raise ValueError("tokens_per_sec > 0, prompt_ms >= 0, output_tokens >= 1 and slots >= 1")
        self.node_id = node_id
        self.models = list(models)
        self.hardware = hardware
        self.addr = addr
        self.tokens_per_sec = tokens_per_sec
        self.prompt_ms = prompt_ms
        self.output_tokens = output_tokens
        self.slots = slots
        self.clock = clock if clock is not None else RealClock()

        self._cond = threading.Condition()
        self._running: dict[str, _Running] = {}
        self._seq = 0
        self._silent = False
        self._fail_next: str | None = None

    # ------------------------------------------------------------ controls

    def go_silent(self) -> None:
        """Pull the cable: health() raises and new jobs can't arrive. A running job keeps
        generating, but its result is held until come_back(), like a reply lost in the network."""
        with self._cond:
            self._silent = True
            self._cond.notify_all()

    def come_back(self) -> None:
        """Plug the cable back in. Heartbeats resume and seq keeps counting up; held results are sent."""
        with self._cond:
            self._silent = False
            self._cond.notify_all()

    def fail_next(self, error: str = "simulated failure") -> None:
        """Make the next run() return "failed" with this error, right away."""
        with self._cond:
            self._fail_next = error

    @property
    def silent(self) -> bool:
        with self._cond:
            return self._silent

    # ------------------------------------------------------------ messages

    def register(self) -> Register:
        """Its Register message. Registering starts seq over: the next heartbeat is seq 1."""
        with self._cond:
            self._seq = 0
            return Register(node_id=self.node_id, addr=self.addr, hardware=self.hardware,
                            models=list(self.models))

    def health(self) -> Heartbeat:
        """The node's status now. Raises NodeUnreachable while silent.

        Every call is one beat: a call while silent still uses up a seq number (the beat was sent
        and lost), so after come_back() the Scheduler sees a gap in seq, as with a real cable."""
        with self._cond:
            self._seq += 1
            if self._silent:
                raise NodeUnreachable(f"{self.node_id} is not answering")
            now = self.clock.now()
            runs = list(self._running.values())
            busy = len(runs) >= self.slots
            ram = min(self.hardware.ram_mb, 512 + 1024 * len(runs))  # base + one model's working set
            return Heartbeat(
                node_id=self.node_id, seq=self._seq, status="busy" if busy else "ok",
                usage=Usage(cpu_pct=95.0 if runs else 3.0, ram_used_mb=ram, vram_used_mb=0),
                jobs=[r.job.job_id for r in runs], models=list(self.models),
                progress=[Progress(job_id=r.job.job_id, attempt=r.job.attempt, tokens_out=r.tokens_at(now))
                          for r in runs])

    # ------------------------------------------------------------ work

    def run(self, job: JobAssign) -> JobResult:
        """Run one attempt and block until it ends. Raises NodeUnreachable if the node is silent,
        since the JobAssign can't reach it."""
        with self._cond:
            if self._silent:
                raise NodeUnreachable(f"{self.node_id} is not answering")
            start = self.clock.now()

            # Refusals come back at once, before any work.
            error = None
            if self._fail_next is not None:
                error, self._fail_next = self._fail_next, None
            elif job.model not in self.models:
                error = f"model {job.model!r} is not loaded on {self.node_id}"
            elif job.job_id in self._running:
                error = f"job {job.job_id!r} is already running on {self.node_id}"
            elif len(self._running) >= self.slots:
                error = f"{self.node_id} has no free slot ({self.slots} in use)"
            if error is not None:
                return self._result(job, "failed", None, error, Metrics(
                    latency_ms=0, tokens_in=None, tokens_out=None, ttft_ms=None, prompt_ms=None))

            tps = self.tokens_per_sec
            target = min(self.output_tokens, job.params.get("max_tokens", self.output_tokens))
            first = start + self.prompt_ms / 1000
            active = _Running(job=job, started=start, first_token_at=first,
                           done_at=first + target / tps, target_tokens=target, tokens_per_sec=tps)
            self._running[job.job_id] = active

            try:
                # Generate until done or cancelled.
                while not active.cancelled:
                    now = self.clock.now()
                    if now >= active.done_at - _EPS:
                        break
                    self.clock.wait(self._cond, active.done_at - now)
                ended = min(self.clock.now(), active.done_at)
                tokens = active.target_tokens if not active.cancelled else active.tokens_at(ended)

                # A result can't leave a silent node: hold it until the cable is back.
                while self._silent:
                    self.clock.wait(self._cond, 3600)
            finally:
                del self._running[job.job_id]

            latency_ms = (self.clock.now() - start) * 1000
            prompt_done = ended >= first - _EPS
            metrics = Metrics(
                latency_ms=latency_ms,
                tokens_in=_estimate_tokens(job.prompt),
                tokens_out=tokens,
                ttft_ms=(self.prompt_ms + 1000 / tps) if tokens > 0 else None,
                prompt_ms=self.prompt_ms if prompt_done else None,
            )
            if active.cancelled:
                return self._result(job, "cancelled", None, None, metrics)
            output = f"[{job.model} model on {self.node_id}, {job.step}] {job.prompt}"
            return self._result(job, "done", output, None, metrics)

    def cancel(self, job_id: str) -> None:
        """Stop that job if it is generating; its run() returns "cancelled". Unknown job, a job
        that already finished, or a second call: nothing happens."""
        with self._cond:
            run = self._running.get(job_id)
            if run is not None and self.clock.now() < run.done_at:
                run.cancelled = True
                self._cond.notify_all()

    def _result(self, job: JobAssign, status: str, output, error, metrics: Metrics) -> JobResult:
        # attempt is echoed from the JobAssign, so the Scheduler can drop late attempts
        return JobResult(job_id=job.job_id, node_id=self.node_id, attempt=job.attempt, status=status,
                         output=output, error=error, metrics=metrics)


def _estimate_tokens(text: str) -> int:
    """About 4 characters per token, the usual rule of thumb for English; at least 1."""
    return max(1, round(len(text) / 4))
