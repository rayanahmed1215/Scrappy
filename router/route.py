# SPDX-License-Identifier: AGPL-3.0-only
"""The route format: the one thing the Router hands to Cluster.

A route says what a query needs (which models, in what order) and why it was chosen.
It never names a node; the Scheduler picks nodes. See documentation/route_format.md.

    {
      "version": 1,
      "route": "refine",
      "steps": [
        {"name": "draft",   "model": "talk",   "uses_previous": false},
        {"name": "improve", "model": "refine", "uses_previous": true}
      ],
      "decision": {"source": "router", "reason": "refine ahead of code by 0.31", ...}
    }
"""

import json
from pathlib import Path

ROUTES = Path(__file__).with_name("routes.json")
VERSION = 1  # bump when a field is removed, renamed or changes meaning


def _check_steps(route: str, steps) -> None:
    """Raise ValueError (with the reason) if a route's steps are malformed."""
    if not isinstance(steps, list) or not steps:
        raise ValueError(f"route {route!r} needs a non-empty list of steps")
    names = set()
    for i, step in enumerate(steps):
        if not isinstance(step, dict):
            raise ValueError(f"route {route!r} step {i} must be an object")
        for field in ("name", "model"):
            if not isinstance(step.get(field), str) or not step[field]:
                raise ValueError(f"route {route!r} step {i} needs a non-empty string {field!r}")
        if not isinstance(step.get("uses_previous", False), bool):
            raise ValueError(f"route {route!r} step {i}: 'uses_previous' must be true or false")
        if i == 0 and step.get("uses_previous", False):
            raise ValueError(f"route {route!r}: the first step has no previous step to use")
        if step["name"] in names:
            raise ValueError(f"route {route!r} repeats the step name {step['name']!r}")
        names.add(step["name"])


def load_routes(path=ROUTES) -> dict:
    """Read {route: {"steps": [...]}} and check every route's steps."""
    routes = json.loads(Path(path).read_text())
    for name, definition in routes.items():
        if not isinstance(definition, dict):
            raise ValueError(f"route {name!r} must be an object with 'steps'")
        _check_steps(name, definition.get("steps"))
    return routes


def make_route(name: str, routes: dict | None = None, reason: str = "chosen directly",
               source: str = "rule", **details) -> dict:
    """Build the route document for one route.

    The Router passes source="router" plus its score, margin, match and runner_up.
    A rule or a CLI flag can call this directly, so Cluster doesn't need the Router.
    """
    routes = load_routes() if routes is None else routes
    if name not in routes:
        raise ValueError(f"unknown route {name!r}; known routes: {sorted(routes)}")
    route = {
        "version": VERSION,
        "route": name,
        # uses_previous is always written out, so the reader needs no defaults
        "steps": [{"name": s["name"], "model": s["model"],
                   "uses_previous": s.get("uses_previous", False)}
                  for s in routes[name]["steps"]],
        "decision": {"source": source, "reason": reason, **details},
    }
    validate_route(route)
    return route


def validate_route(route: dict) -> None:
    """Raise ValueError (with the reason) if a route document doesn't follow the format."""
    if not isinstance(route, dict):
        raise ValueError("a route must be an object")
    if route.get("version") != VERSION:
        raise ValueError(f"route version {route.get('version')!r} is not {VERSION}")
    name = route.get("route")
    if not isinstance(name, str) or not name:
        raise ValueError("a route needs a non-empty string 'route'")
    _check_steps(name, route.get("steps"))
    for i, step in enumerate(route["steps"]):
        if "uses_previous" not in step:
            raise ValueError(f"route {name!r} step {i} must state 'uses_previous'")
    decision = route.get("decision")
    if not isinstance(decision, dict):
        raise ValueError(f"route {name!r} needs a 'decision' object")
    for field in ("source", "reason"):
        if not isinstance(decision.get(field), str) or not decision[field]:
            raise ValueError(f"route {name!r} decision needs a non-empty string {field!r}")
    json.dumps(route)  # must survive the network: plain JSON types only
