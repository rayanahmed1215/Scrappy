from dotenv import load_dotenv
load_dotenv()

from router.router import Router, load_examples
from models.local import run_route


# Main entry point for Scrappy CLI
def main():

    # Seed examples come from router/examples.json (the same ones the eval uses).
    # Unsure queries fall back to talk, which stays local.
    router = Router()
    router.add_rules(load_examples())

    # Infinite loop for continuous user interaction
    while True:

        # Get user input query
        query = input("You: ")

        # Exit condition
        if query.lower() in {"exit", "quit"}:
            break

        # Route the query: the plan is the route document Cluster will take (steps, models, reason)
        plan = router.plan(query)
        response = run_route(query, plan)

        # Output routing decision, why it was made, the steps it needs, and the response
        steps = " -> ".join(f"{s['name']} ({s['model']} model)" for s in plan["steps"])
        print(f"Route: {plan['route']} ({plan['decision']['reason']})")
        print(f"Steps: {steps}")
        print(f"Scrappy: {response}")


# Run the program only if this file is executed directly
if __name__ == "__main__":
    main()
