#track nodes (health, avcailablility...)
#track jobs(workload, progress...)

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Literal

from cluster.messages import Hardware,
Heartbeat, Register, Usage, NodeReportedStatus

Health = Literal["ok","suspect","dead"]

HEARTBEAT_INTERVAL_S = 5.0
SUSPECT_AFTER_S = 5.0     # one missed beat
DEAD_AFTER_S = 15.0       # three missed beats

@dataclass
class NodeRecord:
    node_id: str
    addr: str
    hardware: Hardware # budget of node
    modles: set[str] # model aliases
    status: NodeReportedStatus="ok" #last reported status
    usage: Usage | None = None # last reported usage
    last_seq: int=0 # last heartbeat seq seen
    last_seen: float = 0.0 # time since last hearbeat
    health: Health="ok" # concluded from recieved/missed heartbeats
    jobs: set[str] = field(default_factory=set) # job_id's on this node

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


def register(self, reg: Register, now: float | None = None) -> NodeRecord:
    # take register obj
    # create noderecord obj

def on_heartbeat(self, hb: Heartbeat, now: float | None = None) -> NodeRecord:
    # take hearbeat obj, it will correspond to a node
    # create new noderecord
    # replace old node


def classify_health(self, node: NodeRecord, now: float) -> Health:
    age = now - node.last_seen
    if age >= DEAD_AFTER_S:
        return "dead"
    if age >= SUSPECT_AFTER_S:
        return "suspect"
    return "ok"


def sweep(self, now:float | None= None) -> list[str]:
    # ???
