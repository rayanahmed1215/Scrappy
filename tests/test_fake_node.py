# SPDX-License-Identifier: AGPL-3.0-only
"""Offline tests for FakeNode (cluster/fake_node.py). A ManualClock keeps them fast and exact.

Run from the repo root:  python -m pytest tests/test_fake_node.py
"""

import time
from concurrent.futures import ThreadPoolExecutor

import pytest

from cluster import messages as m
from cluster.fake_node import FakeNode, ManualClock, NodeUnreachable, RealClock

POOL = ThreadPoolExecutor(max_workers=8)
WAIT = 2.0  # real seconds a test waits for a thread before calling it stuck


def check(msg: m.Message) -> m.Message:
    """Every message FakeNode makes must pass the validator, as it would on the network."""
    m.validate(msg.to_dict(), expect=msg.TYPE)
    return msg


def job(job_id="j-21", attempt=1, model="talk", prompt="Write a haiku about old laptops", **params):
    return m.JobAssign(job_id=job_id, query_id="q-8f3a", step="answer", model=model, prompt=prompt,
                       params=params, attempt=attempt)


@pytest.fixture
def clock():
    return ManualClock()


@pytest.fixture
def node(clock):
    # 200 ms prompt, then 20 tokens at 10/s: a job takes 2.2 s of clock time
    return FakeNode("node-1", models=["talk", "code"], tokens_per_sec=10, prompt_ms=200,
                    output_tokens=20, clock=clock)


def start(node, j):
    """Run j on a worker thread, as the Scheduler would, and wait until the node lists it."""
    future = POOL.submit(node.run, j)
    deadline = time.monotonic() + WAIT
    while j.job_id not in node.health().jobs:
        if future.done():
            return future  # it ended at once (a refusal); let the test read the result
        assert time.monotonic() < deadline, "job never started"
        time.sleep(0.001)
    return future


def finish(future) -> m.JobResult:
    return check(future.result(timeout=WAIT))


# ---------------------------------------------------------------- shape

def test_is_a_node(node):
    assert isinstance(node, m.Node)


def test_register(node):
    reg = check(node.register())
    assert reg.node_id == "node-1"
    assert reg.models == ["talk", "code"]
    assert reg.hardware.cpu_cores == 4


def test_register_uses_the_given_budget(clock):
    hw = m.Hardware(cpu_cores=1.5, ram_mb=3072, gpu=None, vram_mb=0, arch="aarch64")
    reg = check(FakeNode("node-2", models=[], hardware=hw, addr="10.88.0.12:7100", clock=clock).register())
    assert reg.hardware == hw and reg.addr == "10.88.0.12:7100"


def test_idle_heartbeat(node):
    hb = check(node.health())
    assert hb.status == "ok" and hb.jobs == [] and hb.progress == []
    assert hb.models == ["talk", "code"]


def test_bad_settings_are_refused(clock):
    with pytest.raises(ValueError):
        FakeNode("n", models=[], tokens_per_sec=0, clock=clock)


# ---------------------------------------------------------------- run

def test_run_blocks_then_returns_realistic_metrics(node, clock):
    future = start(node, job(attempt=3))
    clock.advance(2.1)
    time.sleep(0.01)
    assert not future.done(), "run() returned before the job's time was up"
    clock.advance(0.1)
    result = finish(future)
    assert result.status == "done" and result.error is None
    assert result.attempt == 3, "attempt must be echoed from the JobAssign"
    assert result.node_id == "node-1" and result.job_id == "j-21"
    assert "Write a haiku" in result.output
    mt = result.metrics
    assert mt.tokens_out == 20
    assert mt.prompt_ms == 200
    assert mt.ttft_ms == pytest.approx(300)  # prompt + one token at 10/s
    assert mt.latency_ms == pytest.approx(2200)
    assert mt.tokens_in == round(len("Write a haiku about old laptops") / 4)


def test_max_tokens_caps_the_output(node, clock):
    future = start(node, job(max_tokens=5))
    clock.advance(0.2 + 0.5)
    result = finish(future)
    assert result.metrics.tokens_out == 5
    assert result.metrics.latency_ms == pytest.approx(700)


def test_busy_with_growing_progress(node, clock):
    future = start(node, job(attempt=2))
    seen = []
    for step in (0.0, 0.2, 0.5, 0.5, 0.5):
        clock.advance(step)
        hb = check(node.health())
        assert hb.status == "busy" and hb.jobs == ["j-21"]
        assert hb.progress[0].attempt == 2
        seen.append(hb.progress[0].tokens_out)
        assert hb.usage.cpu_pct > 50
    assert seen == [0, 0, 5, 10, 15]
    clock.advance(1)
    finish(future)
    hb = check(node.health())
    assert hb.status == "ok" and hb.jobs == []


def test_slow_node_is_busy_not_dead(clock):
    node = FakeNode("slow", models=["talk"], tokens_per_sec=0.5, prompt_ms=0, output_tokens=10, clock=clock)
    future = start(node, job())
    before = check(node.health()).progress[0].tokens_out
    clock.advance(4)
    hb = check(node.health())
    assert hb.status == "busy"
    assert hb.progress[0].tokens_out == before + 2, "a slow node still shows tokens moving"
    clock.advance(20)
    assert finish(future).status == "done"


def test_unknown_model_fails_at_once(node):
    result = check(node.run(job(model="refine")))
    assert result.status == "failed" and "'refine' is not loaded" in result.error


def test_no_free_slot_fails(node, clock):
    future = start(node, job("j-1"))
    result = check(node.run(job("j-2")))
    assert result.status == "failed" and "no free slot" in result.error
    clock.advance(3)
    finish(future)


def test_two_slots_run_side_by_side(clock):
    node = FakeNode("node-1", models=["talk"], slots=2, tokens_per_sec=10, prompt_ms=0, output_tokens=10,
                    clock=clock)
    a = start(node, job("j-1"))
    assert check(node.health()).status == "ok", "one of two slots free"
    b = start(node, job("j-2"))
    assert check(node.health()).status == "busy"
    clock.advance(1)
    assert finish(a).status == finish(b).status == "done"


# ---------------------------------------------------------------- fail_next

def test_fail_next_fails_only_the_next_run(node, clock):
    node.fail_next("model crashed")
    result = check(node.run(job(attempt=4)))
    assert result.status == "failed" and result.error == "model crashed" and result.attempt == 4
    assert result.output is None
    future = start(node, job())
    clock.advance(3)
    assert finish(future).status == "done"


# ---------------------------------------------------------------- cancel

def test_cancel_during_run(node, clock):
    future = start(node, job(attempt=2))
    clock.advance(0.2 + 0.7)  # 7 tokens in
    POOL.submit(node.cancel, "j-21").result(timeout=WAIT)  # from another thread
    result = finish(future)
    assert result.status == "cancelled" and result.attempt == 2
    assert result.metrics.tokens_out == 7
    assert check(node.health()).jobs == []


def test_cancel_twice_or_unknown_is_safe(node, clock):
    node.cancel("never-seen")
    future = start(node, job())
    node.cancel("j-21")
    node.cancel("j-21")
    assert finish(future).status == "cancelled"
    node.cancel("j-21")  # already over


def test_cancel_before_first_token(node, clock):
    future = start(node, job())
    node.cancel("j-21")
    result = finish(future)
    assert result.status == "cancelled"
    assert result.metrics.tokens_out == 0 and result.metrics.ttft_ms is None and result.metrics.prompt_ms is None


def test_cancel_after_done_changes_nothing(node, clock):
    future = start(node, job())
    clock.advance(5)
    result = finish(future)
    node.cancel("j-21")
    assert result.status == "done"


# ---------------------------------------------------------------- go_silent / come_back

def test_go_silent_then_come_back(node):
    first = node.health().seq
    node.go_silent()
    assert node.silent
    for _ in range(3):
        with pytest.raises(NodeUnreachable):
            node.health()
    with pytest.raises(ConnectionError):  # what the Scheduler should catch
        node.health()
    node.come_back()
    hb = check(node.health())
    assert hb.seq == first + 5, "lost beats leave a gap in seq"


def test_silent_node_takes_no_new_job(node):
    node.go_silent()
    with pytest.raises(NodeUnreachable):
        node.run(job())


def test_cable_pulled_mid_answer(node, clock):
    """The demo moment: the result is held while silent and only arrives after come_back."""
    future = start(node, job())
    clock.advance(1)
    node.go_silent()
    clock.advance(5)  # generation finishes while the cable is out
    time.sleep(0.02)
    assert not future.done(), "a silent node's result must not get out"
    node.come_back()
    result = finish(future)
    assert result.status == "done" and result.metrics.tokens_out == 20
    assert result.metrics.latency_ms == pytest.approx(6000), "latency counts until the result is sent"


def test_seq_always_increases(node, clock):
    seqs = []
    for i in range(30):
        if i == 10:
            node.go_silent()
        if i == 15:
            node.come_back()
        try:
            seqs.append(node.health().seq)
        except NodeUnreachable:
            pass
    assert seqs == sorted(set(seqs)) and len(seqs) == 25


def test_register_starts_seq_over(node):
    node.health()
    node.health()
    node.register()
    assert node.health().seq == 1


# ---------------------------------------------------------------- clocks

def test_real_clock_with_speed_factor():
    node = FakeNode("node-1", models=["talk"], tokens_per_sec=10, prompt_ms=200, output_tokens=20,
                    clock=RealClock(speed=200))
    began = time.monotonic()
    result = check(node.run(job()))
    assert time.monotonic() - began < 0.5  # 2.2 s of clock time at 200x
    assert result.status == "done" and result.metrics.latency_ms >= 2200


def test_clocks_refuse_bad_input():
    with pytest.raises(ValueError):
        RealClock(speed=0)
    with pytest.raises(ValueError):
        ManualClock().advance(-1)
