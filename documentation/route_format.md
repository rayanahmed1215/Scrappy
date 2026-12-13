# Route format (version 1)

The route is the one thing the Router hands to Cluster. It says what a query needs (which models, in what order) and why it was chosen. It never names a node: the Scheduler picks nodes from NodeWatch's reports.

Status: **proposal, version 1.** Implemented on the Router side (`router/route.py`). On the Cluster side, `cluster/messages.py` checks it when it arrives inside a Task, but nothing runs it yet, so it can still change. Once the Scheduler depends on it, changes need agreement first.

## The document

A route is plain JSON, so it can go over the network as is.

```json
{
  "version": 1,
  "route": "refine",
  "steps": [
    {"name": "draft",   "model": "talk",   "uses_previous": false},
    {"name": "improve", "model": "refine", "uses_previous": true}
  ],
  "decision": {
    "source": "router",
    "reason": "refine ahead of talk by 0.11",
    "score": 0.713,
    "margin": 0.111,
    "match": "Write an essay about",
    "runner_up": "talk"
  }
}
```

## Fields

| Field | Type | Meaning |
|---|---|---|
| `version` | int | Format version, currently `1`. Reject a version you don't know. |
| `route` | string | Route name: `code`, `talk` or `refine`. For logs and telemetry; Cluster should act on `steps`, not on the name. |
| `steps` | list, at least one | The model calls the query needs, run in list order. |
| `steps[].name` | string | What the step does (`answer`, `draft`, `improve`). Unique within a route. |
| `steps[].model` | string | A model alias, not a file name. See below. |
| `steps[].uses_previous` | bool | `false`: the step gets the query. `true`: it gets the query and the output of the step before it. Always `false` on the first step. Always written out. |
| `decision.source` | string | Who chose the route: `router`, `rule` or `user`. |
| `decision.reason` | string | Why, in plain words. Always present. |
| `decision.score` | float, router only | Cosine score of the best example, -1 to 1. |
| `decision.margin` | float, router only | Best route's score minus the runner-up's. Below the Router's `min_margin` the route is the fallback. |
| `decision.match` | string or null, router only | The example query that matched best. |
| `decision.runner_up` | string or null, router only | The second-best route. |

The response to the user is the output of the last step.

## Rules

- **The query is not in the route.** The route describes what the query needs. The query travels next to it in a Task message (`documentation/cluster_messages.md`).
- **Model aliases.** `model` is a name like `code` or `talk`. The route -> models map lives in the Router (`router/routes.json`). The node -> loaded models map lives in Cluster, which resolves an alias to a real model file on a node. The current aliases are placeholders until the team picks models.
- **No nodes, no hardware.** Nothing in a route says where a step runs or how much RAM it needs. The Scheduler works that out from the model and the nodes.
- **Steps on different nodes.** Two steps may run on different nodes. `uses_previous` is what Milestone 6 (shared context) has to carry between them.
- **The Router is optional.** `make_route("code", reason="user passed --route code", source="user")` builds the same document from a rule or a CLI flag. In that case `decision` holds only `source` and `reason`.
- **Readers ignore fields they don't know.** New optional fields can be added without a version bump. Removing, renaming or changing the meaning of a field bumps `version`.

## Where it lives

| File | Purpose |
|---|---|
| `router/routes.json` | Route definitions: route -> steps and model aliases |
| `router/route.py` | `load_routes()`, `make_route()`, `validate_route()` |
| `router/router.py` | `Router.plan(query)` decides and returns the route document |

Cluster must not import from `router/`. This document is the contract; `validate_route()` is the Router's own check that it follows it.

## Open questions for the team

1. Is `uses_previous` enough for Milestone 6, or does a step need to name which earlier step it reads?
2. Model aliases: which real models do `code`, `talk` and `refine` map to, and where does Cluster keep that mapping?
3. Constraints (for example a token limit or a latency target) are left out of version 1 because nothing would read them yet. They can be added as optional fields when the Scheduler needs them.
