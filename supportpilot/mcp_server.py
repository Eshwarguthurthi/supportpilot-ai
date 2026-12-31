"""MCP server with the tools the support agent may use.

There is deliberately no tool to approve or pay a refund. customer_id and
conversation_id are filled in by the agent runtime from the logged-in session and are
hidden from the language model (see agent.SESSION_ARGS).

Run on its own with:  python -m supportpilot.mcp_server
"""

from typing import Annotated

from mcp.server.fastmcp import FastMCP
from pydantic import Field

from .config import Settings
from .rag import PolicyIndex
from .refunds import Decision, Outcome, Reason, money
from .store import NotFound, Store

OrderId = Annotated[str, Field(pattern=r"^ORD-\d{1,10}$", description="Order number, e.g. ORD-1001")]
Sku = Annotated[str, Field(max_length=40, description="Item SKU exactly as returned by get_order")]
RefundReason = Annotated[Reason, Field(description=(
    "Why the customer wants the refund, from what they said. Ask if they have not said."))]


def build_server(store: Store) -> FastMCP:
    mcp = FastMCP("supportpilot", log_level="WARNING")
    index = PolicyIndex()

    def missing(what: str) -> dict:
        # Same answer whether it does not exist or belongs to someone else.
        return {"error": f"No such {what} on this customer's account."}

    def describe(d: Decision) -> dict:
        return {"outcome": d.outcome, "rule_codes": list(d.codes), "explanation": d.explanation,
                "refund_amount": money(d.amount) if d.amount else None}

    @mcp.tool()
    def list_orders(customer_id: str) -> dict:
        """List the customer's orders, newest first. Use when they have not given an order number."""
        return {"orders": store.list_orders(customer_id)}

    @mcp.tool()
    def get_order(customer_id: str, order_id: OrderId) -> dict:
        """Get one order: status, tracking, delivery date, items with SKUs, and any refund status."""
        try:
            order = store.get_order(customer_id, order_id)
        except NotFound:
            return missing("order")
        for item in order["items"]:
            item["unit_price"] = money(item["unit_price"])
            item["final_sale"] = bool(item["final_sale"])
        return order

    @mcp.tool()
    def search_policies(
        query: Annotated[str, Field(max_length=300, description="What to look up, in plain words")],
    ) -> dict:
        """Search the store's policies on refunds, shipping, warranty and exchanges."""
        return {"results": index.search(query)}

    @mcp.tool()
    def check_refund_eligibility(
        customer_id: str, order_id: OrderId, sku: Sku, reason: RefundReason
    ) -> dict:
        """Check whether one item can be refunded and for how much. Changes nothing.

        The outcome is final: eligible, ineligible, or escalate (needs a specialist).
        """
        try:
            return describe(store.check_refund(customer_id, order_id, sku, reason))
        except NotFound:
            return missing("order item")

    @mcp.tool()
    def request_refund(
        customer_id: str, conversation_id: str, order_id: OrderId, sku: Sku, reason: RefundReason
    ) -> dict:
        """Submit a refund for one item to the human review queue. This does not pay the refund.

        Use only when the customer has asked for the refund. Eligibility is checked again.
        """
        try:
            decision, refund_id = store.request_refund(
                conversation_id, customer_id, order_id, sku, reason)
        except NotFound:
            return missing("order item")
        result = describe(decision)
        if decision.outcome is Outcome.ELIGIBLE:
            result |= {"refund_id": refund_id, "status": "pending_human_approval"}
        return result

    @mcp.tool()
    def escalate_to_specialist(
        customer_id: str, conversation_id: str,
        summary: Annotated[str, Field(max_length=500, description="What the specialist needs to know")],
    ) -> dict:
        """Hand the case to a human specialist: over-limit refunds, missing parcels, cancellations,
        complaints, or whenever the customer asks for a person."""
        return {"ticket_id": store.escalate(conversation_id, customer_id, summary), "status": "open"}

    return mcp


if __name__ == "__main__":
    settings = Settings()
    store = Store(settings.db_path)
    store.init(demo_data=settings.demo_data)
    build_server(store).run()
