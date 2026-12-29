"""LangGraph drives extraction, decision and conditional action; state recovery is in SQLite."""
from typing import TypedDict
from langgraph.graph import StateGraph, START, END

from .extraction import Extraction, extract
from .rules import Decision
from .store import Store


class State(TypedDict, total=False):
    job: dict
    extracted: Extraction
    decision: Decision
    result: str


def build_graph(store: Store):
    def extraction_node(state):
        job = state["job"]
        return {"extracted": extract(store.settings, job["filename"], job["source"])}

    def reconcile(state):
        return {"decision": store.assess(state["job"]["id"], state["extracted"])}

    def route(state):
        return "post" if state["decision"].auto_post else "review"

    def complete(state, destination):
        job = state["job"]
        return {"result": store.finalize(job["id"], job["claim_token"], state["extracted"], destination)}

    graph = StateGraph(State)
    graph.add_node("extract", extraction_node)
    graph.add_node("reconcile", reconcile)
    graph.add_node("post", lambda state: complete(state, "post"))
    graph.add_node("review", lambda state: complete(state, "review"))
    graph.add_edge(START, "extract")
    graph.add_edge("extract", "reconcile")
    graph.add_conditional_edges("reconcile", route, {"post": "post", "review": "review"})
    graph.add_edge("post", END)
    graph.add_edge("review", END)
    return graph.compile()
