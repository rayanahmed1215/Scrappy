# Scrappy DevLog 6 — Route Format

## Overview

Added the standardized route format: the document the Router hands to Cluster. Until now the Router returned only a route name (`code`, `talk`, `refine`), and what that route needed was hardcoded in the placeholder handlers. A route is now a small JSON document listing the steps, the model each step needs, and the reason it was chosen.

---

## Architecture

client → main.py → router → embedder → cosine similarity → margin check → route name → route document (steps, models, reason) → Cluster (placeholder for now) → response

---

## Components

### router/route.py *
New. `load_routes()`, `make_route()` and `validate_route()`. Builds and checks the route document.

### router/routes.json *
New. The route → models map: each route's steps and model aliases.

### router.py *
`Router.plan(query)` decides and returns the route document. `decide()` and `route()` are unchanged. Examples and fallbacks that name an unknown route now fail at startup.

### main.py *
Uses `plan()` and prints the steps along with the route and reason.

### local.py *
`run_route(query, route)` walks a route's steps in order, as a stand-in for Cluster. The old per-route handlers are still there but the CLI no longer uses them.

### tests/test_router.py *
11 new offline tests for the format (28 total).

### documentation/route_format.md *
New. The contract for the team: fields, rules and open questions.

---

## Current Behavior

- `router.plan("...")` returns `{"version", "route", "steps", "decision"}`.
- Steps run in order. Each has a `name`, a `model` alias and `uses_previous` (whether it also gets the previous step's output). Refine is two steps: draft, then improve.
- `decision` carries the source and reason, plus the Router's score, margin, match and runner-up.
- The same document can be built without the Router: `make_route("code", reason=..., source="user")`.
- Routing itself did not change. Eval before and after: 219/225 (97%), 39/40 vague on talk, 4.0 ms/query.

---

## Known Limitations

- Nothing in Cluster reads the format yet, so it is untested as a real hand-off.
- Model aliases (`code`, `talk`, `refine`) are placeholders. No real models are mapped to them.
- No constraints (token limits, latency targets) in version 1.
- `uses_previous` only reaches one step back.

---

## Implementation Notes

- The query is not part of the route. The route says what the query needs; the query travels next to it when a task is submitted.
- The route never names a node or hardware. That stays with the Scheduler.
- `uses_previous` is always written out so the reader needs no defaults.
- Unknown fields are ignored by readers, so optional fields can be added without bumping the version.
- Cluster does not import from `router/`. The doc is the contract.

---

## Next Steps

- Review the format with the team, especially Andrew (Scheduler) and whoever takes Workplace.
- Pick real models for the aliases.
- Decide the task-submit shape (query + route) as part of the Scheduler API.
- Remove the old per-route handlers once nothing needs them.
