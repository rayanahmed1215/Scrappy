# Placeholder handlers, one per route. Real inference comes from Cluster later.


def run_code(query: str) -> str:
    return f"[CODE MODEL] {query}"


def run_talk(query: str) -> str:
    return f"[TALK MODEL] {query}"


def run_refine(query: str) -> str:
    # Refine is two steps: one model drafts, a second improves the draft
    draft = f"[DRAFT] {query}"
    return f"[REFINED] {draft}"


HANDLERS = {"code": run_code, "talk": run_talk, "refine": run_refine}


def run_route(query: str, route: dict) -> str:
    """Stand-in for Cluster: run a route document's steps in order.
    Every step gets the query; a step with uses_previous also gets the step before it's output."""
    output = None
    for step in route["steps"]:
        prompt = f"{query} <- {output}" if step["uses_previous"] else query
        output = f"[{step['model']} model, {step['name']}] {prompt}"
    return output
