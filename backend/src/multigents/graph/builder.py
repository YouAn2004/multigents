"""LangGraph StateGraph assembly for the MultiGents bug-fix pipeline."""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph

from multigents.graph.nodes import create_nodes
from multigents.graph.router import recovery_router_node, route_after_recovery
from multigents.llm import LLMClient
from multigents.sandbox import SandboxRunner
from multigents.schemas import PipelineState, RunStatus, TraceEvent


@dataclass(frozen=True)
class GraphDeps:
    """Injected infrastructure and runtime dependencies for the pipeline graph."""

    llm: LLMClient
    sandbox: SandboxRunner
    runs_root: Path
    sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep
    event_sink: Callable[[TraceEvent], None] | None = None


def _route_after_prepare(state: PipelineState) -> str:
    if state.get("status") == RunStatus.ESCALATED_HUMAN:
        return "human_gate"
    return "triage_agent"


def _route_after_triage(state: PipelineState) -> str:
    if state.get("status") == RunStatus.UNREPRODUCIBLE:
        return END
    if state.get("last_error") is not None:
        return "recovery_router"
    return "planner_agent"


def _route_or_recover(next_node: str) -> Callable[[PipelineState], str]:
    def _route(state: PipelineState) -> str:
        if state.get("last_error") is not None:
            return "recovery_router"
        return next_node

    return _route


def _route_after_finalize(state: PipelineState) -> str:
    if state.get("status") == RunStatus.ESCALATED_HUMAN:
        return "human_gate"
    return END


def build_graph(deps: GraphDeps, checkpointer: BaseCheckpointSaver) -> CompiledStateGraph:
    """Compile the MultiGents StateGraph with injected dependencies and checkpointer."""
    nodes = create_nodes(deps)

    def _recovery_router(state: PipelineState) -> dict[str, Any]:
        prior_count = len(state.get("events") or [])
        update = recovery_router_node(state)
        if deps.event_sink is not None:
            for event in (update.get("events") or [])[prior_count:]:
                deps.event_sink(event)
        return update

    builder = StateGraph(PipelineState)
    builder.add_node("prepare_workspace", nodes["prepare_workspace"])
    builder.add_node("triage_agent", nodes["triage_agent"])
    builder.add_node("planner_agent", nodes["planner_agent"])
    builder.add_node("coder_agent", nodes["coder_agent"])
    builder.add_node("patch_and_verify", nodes["patch_and_verify"])
    builder.add_node("recovery_router", _recovery_router)
    builder.add_node("human_gate", nodes["human_gate"])
    builder.add_node("finalize_export", nodes["finalize_export"])

    builder.add_edge(START, "prepare_workspace")
    builder.add_conditional_edges(
        "prepare_workspace",
        _route_after_prepare,
        {"human_gate": "human_gate", "triage_agent": "triage_agent"},
    )
    builder.add_conditional_edges(
        "triage_agent",
        _route_after_triage,
        {END: END, "recovery_router": "recovery_router", "planner_agent": "planner_agent"},
    )
    builder.add_conditional_edges(
        "planner_agent",
        _route_or_recover("coder_agent"),
        {"recovery_router": "recovery_router", "coder_agent": "coder_agent"},
    )
    builder.add_conditional_edges(
        "coder_agent",
        _route_or_recover("patch_and_verify"),
        {"recovery_router": "recovery_router", "patch_and_verify": "patch_and_verify"},
    )
    builder.add_conditional_edges(
        "patch_and_verify",
        _route_or_recover("human_gate"),
        {"recovery_router": "recovery_router", "human_gate": "human_gate"},
    )
    builder.add_conditional_edges(
        "recovery_router",
        route_after_recovery,
        {"coder_agent": "coder_agent", "human_gate": "human_gate"},
    )
    builder.add_conditional_edges(
        "finalize_export",
        _route_after_finalize,
        {"human_gate": "human_gate", END: END},
    )

    return builder.compile(checkpointer=checkpointer)
