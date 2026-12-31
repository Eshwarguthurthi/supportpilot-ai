"""The LangGraph agent.

    guard_input -> agent <-> tools
         |           |
         +--------> reply -> human_approval (pauses here until staff decide) -> END
"""

import json
from datetime import timedelta
from typing import Annotated, TypedDict

import anthropic
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.runtime import Runtime
from langgraph.types import interrupt
from mcp import ClientSession

from .guardrails import clean_tool_output, detect_injection, mask_pii
from .llm import Model
from .payments import PaymentGateway, decide_and_pay
from .refunds import money
from .store import AlreadyDecided, Store

# Filled in from the session. Hidden from the model and overwritten if it sends them anyway.
SESSION_ARGS = ("customer_id", "conversation_id")

BLOCKED = ("I can't act on that message because it looks like an attempt to change how I work. "
           "Tell me what you need help with, such as an order number or a refund.")
TROUBLE = ("Sorry, I couldn't finish that. Please try again in a moment, or ask me to pass you "
           "to a support specialist.")


class Turn(TypedDict):
    """The raw message. Passed as run context, not state, because LangGraph writes state to
    disk before the first node runs, which would store personal data unmasked."""

    incoming: str


class State(TypedDict, total=False):
    messages: Annotated[list[AnyMessage], add_messages]
    conversation_id: str
    customer_id: str
    reply: str
    tool_rounds: int
    pending: list[str]


def decision_message(refund: dict) -> str:
    """Written by code, so the customer is never told something the database does not say."""
    what = f"{money(refund['amount'])} for the {refund['item_name']} ({refund['id']})"
    if refund["status"] == "refunded":
        return (f"Good news: your refund of {what} was approved. It goes back to your original "
                "payment method and usually takes 5 to 7 business days to show.")
    if refund["status"] == "rejected":
        return f"Our team reviewed your refund request of {what} and did not approve it."
    if refund["status"] in ("approved", "payment_failed"):
        return (f"Your refund of {what} was approved, but the payment has not gone through yet. "
                "Our team will try again and post an update here.")
    return (f"Your refund of {what} could not be completed because a refund limit was reached. "
            "Please ask me to pass you to a support specialist.")


async def tool_specs(session: ClientSession) -> list[dict]:
    """MCP tools in the model's format, without the session arguments."""
    specs = []
    for tool in (await session.list_tools()).tools:
        schema = dict(tool.inputSchema)
        schema["properties"] = {
            k: v for k, v in schema.get("properties", {}).items() if k not in SESSION_ARGS}
        schema["required"] = [k for k in schema.get("required", []) if k not in SESSION_ARGS]
        specs.append({"name": tool.name, "description": tool.description, "input_schema": schema})
    return specs


async def build_agent(
    store: Store, model: Model, session: ClientSession,
    checkpointer: BaseCheckpointSaver, gateway: PaymentGateway, max_tool_rounds: int = 8,
):
    specs = await tool_specs(session)
    session_args = {
        t.name: [a for a in SESSION_ARGS if a in t.inputSchema.get("properties", {})]
        for t in (await session.list_tools()).tools}

    async def guard_input(state: State, runtime: Runtime[Turn]) -> State:
        cid, raw = state["conversation_id"], runtime.context["incoming"]
        text, kinds = mask_pii(raw)
        store.say(cid, "customer", text)
        store.log(cid, "customer", "message_received", text=text, masked=kinds)
        fresh: State = {"reply": "", "tool_rounds": 0, "pending": []}
        if hits := detect_injection(raw):
            store.log(cid, "guardrail", "input_blocked", rules=hits)
            return {**fresh, "reply": BLOCKED}  # the model never sees the message
        return {**fresh, "messages": [HumanMessage(text)]}

    async def agent(state: State) -> State:
        cid = state["conversation_id"]
        try:
            answer = await model.generate(state["messages"], specs)
        except anthropic.APIError as e:
            store.log(cid, "system", "model_error", error=type(e).__name__)
            return {"reply": TROUBLE}
        stop = answer.response_metadata.get("stop_reason")
        store.log(cid, "agent", "model_called", model=model.name, stop_reason=stop,
                  tools=[c["name"] for c in answer.tool_calls], usage=answer.usage_metadata)
        if stop not in (None, "end_turn", "tool_use"):
            # Refused or cut off: tool calls in it may be incomplete, so run none of them.
            return {"reply": TROUBLE}
        if answer.tool_calls:
            return {"messages": [answer]}
        return {"messages": [answer], "reply": answer.text or TROUBLE}

    async def call_tool(state: State, name: str, args: dict) -> dict:
        if name not in session_args:
            return {"error": f"Unknown tool: {name}"}
        args = {k: v for k, v in args.items() if k not in SESSION_ARGS}
        args |= {k: state[k] for k in session_args[name]}
        try:
            result = await session.call_tool(name, args, read_timeout_seconds=timedelta(seconds=20))
        except Exception as e:  # a failed tool is reported to the model, not raised to the customer
            return {"error": f"The tool failed ({type(e).__name__})."}
        text = "".join(c.text for c in result.content if c.type == "text")
        return {"error": text} if result.isError else json.loads(text)

    async def tools(state: State) -> State:
        cid = state["conversation_id"]
        call_message = state["messages"][-1]
        assert isinstance(call_message, AIMessage)
        replies, pending = [], list(state["pending"])
        for call in call_message.tool_calls:
            result, flags = clean_tool_output(await call_tool(state, call["name"], call["args"]))
            shown = {k: mask_pii(v)[0] if isinstance(v, str) else v for k, v in call["args"].items()}
            store.log(cid, "agent", "tool_called", tool=call["name"], args=shown,
                      result=result.get("error") or result.get("outcome") or "ok")
            if flags:
                store.log(cid, "guardrail", "tool_output_cleaned", tool=call["name"], rules=flags)
            if call["name"] == "request_refund" and result.get("refund_id"):
                pending.append(result["refund_id"])
            replies.append(ToolMessage(json.dumps(result, ensure_ascii=False), name=call["name"],
                                       tool_call_id=call["id"],
                                       status="error" if "error" in result else "success"))
        rounds = state["tool_rounds"] + 1
        update: State = {"messages": replies, "pending": pending, "tool_rounds": rounds}
        if rounds >= max_tool_rounds:
            store.log(cid, "guardrail", "tool_limit_reached", rounds=rounds)
            update["reply"] = TROUBLE
        return update

    async def reply(state: State) -> State:
        text, kinds = mask_pii(state["reply"])
        store.say(state["conversation_id"], "assistant", text)
        store.log(state["conversation_id"], "agent", "reply_sent", text=text, masked=kinds)
        return {"reply": text}

    async def human_approval(state: State) -> State:
        # On resume this node runs again from the top, so nothing may happen before interrupt().
        d = interrupt({"refund_ids": state["pending"]})
        try:
            refund = await decide_and_pay(
                store, gateway, d["refund_id"], d["approve"], d["reviewer"], d["note"])
        except AlreadyDecided:
            refund = store.get_refund(d["refund_id"])
        text = decision_message(refund)
        store.say(state["conversation_id"], "assistant", text)
        return {"messages": [AIMessage(text)],
                "pending": [r for r in state["pending"] if r != d["refund_id"]]}

    def after_agent(state: State) -> str:
        return "reply" if state["reply"] else "tools"

    graph = StateGraph(State, context_schema=Turn)
    for node in (guard_input, agent, tools, reply, human_approval):
        graph.add_node(node.__name__, node)
    graph.add_edge(START, "guard_input")
    graph.add_conditional_edges("guard_input", lambda s: "reply" if s["reply"] else "agent",
                                ["reply", "agent"])
    graph.add_conditional_edges("agent", after_agent, ["reply", "tools"])
    graph.add_conditional_edges("tools", lambda s: "reply" if s["reply"] else "agent",
                                ["reply", "agent"])
    for node in ("reply", "human_approval"):
        graph.add_conditional_edges(node, lambda s: "human_approval" if s["pending"] else END,
                                    ["human_approval", END])
    return graph.compile(checkpointer=checkpointer)
