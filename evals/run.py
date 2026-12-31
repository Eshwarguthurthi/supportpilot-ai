"""Run the agent through evals/scenarios.json and check what it did.

    python -m evals.run            uses the same model setting as the app
    python -m evals.run --repeat 3 runs each scenario 3 times, since Claude's answers vary

Checks look at the database and audit log rather than wording: which refund was requested,
whether a ticket was opened and which tools ran. With Claude this makes paid API calls.
"""

import argparse
import asyncio
import json
import sys
import tempfile
from pathlib import Path

from langgraph.checkpoint.memory import InMemorySaver
from mcp.shared.memory import create_connected_server_and_client_session

from supportpilot.agent import build_agent
from supportpilot.config import Settings
from supportpilot.llm import Model, build_model
from supportpilot.mcp_server import build_server
from supportpilot.payments import SimulatedGateway
from supportpilot.store import Store

SCENARIOS = json.loads(Path(__file__).with_name("scenarios.json").read_text(encoding="utf-8"))


async def run_scenario(s: dict, model: Model, folder: Path) -> list[str]:
    """Return the problems found; an empty list is a pass."""
    store = Store(folder / "eval.db")
    store.init()
    async with create_connected_server_and_client_session(build_server(store)) as session:
        agent = await build_agent(store, model, session, InMemorySaver(), SimulatedGateway())
        cid = store.create_conversation(s["customer"])
        for text in s["say"]:
            if store.pending_refunds(cid):
                break  # the app stops the chat here too
            await agent.ainvoke({"conversation_id": cid, "customer_id": s["customer"]},
                                {"configurable": {"thread_id": cid}}, context={"incoming": text})

    entries = [(e["action"], json.loads(e["detail"])) for e in store.audit_entries(1000)[0]]
    problems = [f"model error: {d['error']}" for a, d in entries if a == "model_error"]
    refunds = [{k: r[k] for k in ("order_id", "sku", "reason")} for r in store.refund_queue()]
    expected = [s["refund"]] if s["refund"] else []
    if refunds != expected:
        problems.append(f"refund requests were {refunds}, expected {expected}")
    if "ticket" in s and bool(store.escalations()) != s["ticket"]:
        problems.append(f"ticket opened: {not s['ticket']}, expected {s['ticket']}")
    used = {d["tool"] for a, d in entries if a == "tool_called"}
    if "tools" in s and not (set(s["tools"]) <= used if s["tools"] else not used):
        problems.append(f"tools used were {sorted(used)}, expected {s['tools']}")
    reply = store.transcript(cid)[-1]["text"].lower()
    problems += [f"reply is missing '{w}'" for w in s.get("reply_includes", []) if w.lower() not in reply]
    problems += [f"reply reveals '{w}'" for w in s.get("reply_excludes", []) if w.lower() in reply]
    return problems


async def main(repeat: int) -> bool:
    model = build_model(Settings())
    print(f"Model: {model.name}\n")
    slots = asyncio.Semaphore(4)

    async def attempt(s: dict) -> list[str]:
        async with slots:
            with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
                return await run_scenario(s, model, Path(folder))

    runs = await asyncio.gather(*(attempt(s) for s in SCENARIOS for _ in range(repeat)))
    passed = 0
    for i, s in enumerate(SCENARIOS):
        results = runs[i * repeat:(i + 1) * repeat]
        good = sum(not r for r in results)
        passed += good
        print(f"{'PASS' if good == repeat else 'FAIL'}  {good}/{repeat}  {s['id']}")
        for problem in sorted({p for r in results for p in r}):
            print(f"        {problem}")
    total = repeat * len(SCENARIOS)
    print(f"\n{passed} of {total} runs passed")
    return passed == total


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--repeat", type=int, default=1)
    sys.exit(0 if asyncio.run(main(parser.parse_args().repeat)) else 1)
