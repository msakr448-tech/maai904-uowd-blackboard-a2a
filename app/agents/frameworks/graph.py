"""LangGraph state graphs for knowledge-source reasoning, with a built-in fallback.

`new_graph(schema)` returns a langgraph.graph.StateGraph when LangGraph is installed, otherwise `MiniStateGraph`,
which implements the subset of the same API used here (add_node, add_edge, add_conditional_edges, set_entry_point,
compile().invoke). The agent's graph definition is therefore identical in both cases; `BACKEND` says which ran.
"""
from __future__ import annotations

from typing import Any, Callable

try:  # pragma: no cover - exercised in CI where LangGraph is installed
    from langgraph.graph import END, StateGraph

    BACKEND = "langgraph"
except Exception:  # LangGraph not installed
    StateGraph = None
    END = "__end__"
    BACKEND = "builtin"


class MiniStateGraph:
    """Minimal stand-in with LangGraph's semantics: nodes take the state and return a partial update that is merged
    into it; conditional edges choose the next node from the state; END stops the run."""

    def __init__(self, schema: Any = None) -> None:
        self.nodes: dict[str, Callable[[dict], dict]] = {}
        self.edges: dict[str, str] = {}
        self.branches: dict[str, tuple[Callable[[dict], str], dict[str, str]]] = {}
        self.entry: str | None = None

    def add_node(self, name: str, fn: Callable[[dict], dict]) -> None:
        self.nodes[name] = fn

    def add_edge(self, src: str, dst: str) -> None:
        self.edges[src] = dst

    def add_conditional_edges(self, src: str, router: Callable[[dict], str], mapping: dict[str, str]) -> None:
        self.branches[src] = (router, mapping)

    def set_entry_point(self, name: str) -> None:
        self.entry = name

    def compile(self) -> "MiniStateGraph":
        if self.entry not in self.nodes:
            raise ValueError("entry point not set")
        return self

    def invoke(self, state: dict, config: Any = None) -> dict:
        state, node, steps = dict(state), self.entry, 0
        while node and node != END:
            steps += 1
            if steps > 50:
                raise RuntimeError("graph did not terminate")
            state.update(self.nodes[node](state) or {})
            if node in self.branches:
                router, mapping = self.branches[node]
                node = mapping[router(state)]
            else:
                node = self.edges.get(node, END)
        return state


def new_graph(schema: Any):
    return StateGraph(schema) if BACKEND == "langgraph" else MiniStateGraph(schema)
