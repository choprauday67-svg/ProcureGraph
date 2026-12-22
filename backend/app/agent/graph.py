"""LangGraph StateGraph for one procurement run (thread_id = rfq_id).

START → parse_requirements ─┬─(needs clarification)→ END
                            └→ discover_vendors
   ══ Checkpoint 1: interrupt_before draft_and_send_rfqs ══
   → draft_and_send_rfqs → await_quotes (interrupt until the Gmail listener resumes)
   → polymorphic_quote_parser → evaluate_quotes ─┬→ exception_review (Checkpoint 2) → send_followups ─┬→ await_quotes
                                                 │                                                  ├→ evaluate_quotes (revisions received meanwhile)
                                                 ├→ await_quotes                                    └→ finalize
                                                 └→ finalize → END
"""
from __future__ import annotations

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt
from sqlalchemy import select

from app.agent.common import set_status
from app.agent.nodes.discovery import discover_vendors
from app.agent.nodes.evaluator import (
    evaluate_quotes,
    exception_review,
    finalize,
    route_after_evaluate,
    route_after_followups,
    send_followups,
)
from app.agent.nodes.intake import parse_requirements, route_after_intake
from app.agent.nodes.outreach import draft_and_send_rfqs
from app.agent.nodes.parser import polymorphic_quote_parser
from app.agent.state import ProcurementState
from app.db.models import InboundMessage
from app.db.session import session_scope


async def unprocessed_inbound_ids(rfq_id: str) -> list[str]:
    async with session_scope() as s:
        rows = await s.execute(
            select(InboundMessage.id)
            .where(InboundMessage.rfq_id == rfq_id, InboundMessage.processed.is_(False))
            .order_by(InboundMessage.received_at.asc().nulls_last(), InboundMessage.created_at)
        )
        return list(rows.scalars())


async def await_quotes(state: ProcurementState) -> dict:
    """Durable wait. The DB is the source of truth for new replies, so a resume payload is only a wake-up."""
    rfq_id = state["rfq_id"]
    ids = await unprocessed_inbound_ids(rfq_id)
    if not ids:
        await set_status(rfq_id, "AWAITING_QUOTES")
        interrupt({"checkpoint": "await_quotes", "rfq_id": rfq_id})
        ids = await unprocessed_inbound_ids(rfq_id)
    return {"pending_inbound_ids": ids, "status": "AWAITING_QUOTES"}


def build_graph() -> StateGraph:
    g = StateGraph(ProcurementState)
    g.add_node("parse_requirements", parse_requirements)
    g.add_node("discover_vendors", discover_vendors)
    g.add_node("draft_and_send_rfqs", draft_and_send_rfqs)
    g.add_node("await_quotes", await_quotes)
    g.add_node("polymorphic_quote_parser", polymorphic_quote_parser)
    g.add_node("evaluate_quotes", evaluate_quotes)
    g.add_node("exception_review", exception_review)
    g.add_node("send_followups", send_followups)
    g.add_node("finalize", finalize)

    g.add_edge(START, "parse_requirements")
    g.add_conditional_edges("parse_requirements", route_after_intake, {"end": END, "discover_vendors": "discover_vendors"})
    g.add_edge("discover_vendors", "draft_and_send_rfqs")
    g.add_edge("draft_and_send_rfqs", "await_quotes")
    g.add_edge("await_quotes", "polymorphic_quote_parser")
    g.add_edge("polymorphic_quote_parser", "evaluate_quotes")
    g.add_conditional_edges(
        "evaluate_quotes",
        route_after_evaluate,
        {"exception_review": "exception_review", "await_quotes": "await_quotes", "finalize": "finalize"},
    )
    g.add_edge("exception_review", "send_followups")
    g.add_conditional_edges("send_followups", route_after_followups, {
        "evaluate_quotes": "evaluate_quotes", "await_quotes": "await_quotes", "finalize": "finalize"})
    g.add_edge("finalize", END)
    return g


def compile_graph(checkpointer):
    return build_graph().compile(checkpointer=checkpointer, interrupt_before=["draft_and_send_rfqs"])
