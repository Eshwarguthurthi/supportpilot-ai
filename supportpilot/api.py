"""Web API and pages. Run with:  python -m supportpilot"""

import asyncio
import json
import os
import sys
from collections import defaultdict
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

from fastapi import Cookie, Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from langgraph.types import Command
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from pydantic import BaseModel, Field, StringConstraints

from .agent import build_agent, decision_message
from .auth import SESSION_HOURS, Auth, RateLimiter, User
from .config import ROOT, Settings
from .llm import build_model
from .payments import PaymentGateway, SimulatedGateway, decide_and_pay, pay
from .store import DEMO_PASSWORD, DEMO_USERS, AlreadyDecided, NotFound, Store

STATIC = Path(__file__).parent / "static"
COOKIE = "supportpilot_session"

Text = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]


class SignIn(BaseModel):
    email: str = Field(max_length=200)
    password: str = Field(max_length=200)


class NewMessage(BaseModel):
    text: Text


class RefundDecision(BaseModel):
    approve: bool
    note: str = Field("", max_length=500)


class TicketReply(BaseModel):
    reply: Text


def create_app(settings: Settings | None = None, gateway: PaymentGateway | None = None) -> FastAPI:
    settings = settings or Settings()
    gateway = gateway or SimulatedGateway()
    store = Store(settings.db_path)
    auth = Auth(store)
    model = build_model(settings)
    locks: defaultdict[str, asyncio.Lock] = defaultdict(asyncio.Lock)
    # The per-address limit is looser, because an office or proxy shares one address.
    failed_by_email = RateLimiter(5, 15 * 60)
    failed_by_host = RateLimiter(50, 15 * 60)
    messages = RateLimiter(settings.messages_per_minute, 60)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        store.init(demo_data=settings.demo_data)
        server = StdioServerParameters(
            command=sys.executable, args=["-m", "supportpilot.mcp_server"], cwd=ROOT,
            # The tool process gets the database path but not the API key.
            env={"SUPPORTPILOT_DB": str(settings.db_path.resolve()), "PYTHONUTF8": "1",
                 "SUPPORTPILOT_DEMO_DATA": str(int(settings.demo_data)),
                 **{k: os.environ[k] for k in ("PATH", "SYSTEMROOT", "TEMP") if k in os.environ}})
        async with (
            stdio_client(server) as (read, write),
            ClientSession(read, write) as session,
            AsyncSqliteSaver.from_conn_string(str(settings.checkpoint_path)) as saver,
        ):
            await session.initialize()
            app.state.agent = await build_agent(
                store, model, session, saver, gateway, settings.max_tool_rounds)
            app.state.tools = session
            yield

    app = FastAPI(title="SupportPilot AI", lifespan=lifespan)
    app.state.model_name = model.name

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "same-origin"
        if not request.url.path.startswith(("/docs", "/openapi")):
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        return response

    @app.exception_handler(NotFound)
    async def not_found(_: Request, e: NotFound):
        return JSONResponse({"detail": f"No such {e}."}, status_code=404)

    @app.exception_handler(AlreadyDecided)
    async def already_decided(_: Request, e: AlreadyDecided):
        return JSONResponse({"detail": "Someone has already handled this. Refresh to see the result."},
                            status_code=409)

    # --- who is asking ---

    def signed_in(supportpilot_session: Annotated[str, Cookie()] = "") -> User:
        user = auth.user_for(supportpilot_session) if supportpilot_session else None
        if not user:
            raise HTTPException(401, "Please sign in.")
        return user

    def role(*allowed: str):
        def check(user: Annotated[User, Depends(signed_in)]) -> User:
            if user.role not in allowed:
                raise HTTPException(403, "Your account does not have access to this.")
            return user
        return Depends(check)

    Customer = Annotated[User, role("customer")]
    Staff = Annotated[User, role("staff", "admin")]
    Admin = Annotated[User, role("admin")]

    def own(user: User, conversation_id: str) -> None:
        # Someone else's chat looks the same as one that does not exist.
        if store.conversation_customer(conversation_id) != user.customer_id:
            raise NotFound("conversation")

    # --- sign-in ---

    @app.get("/api/meta")
    def meta():
        demo = [{"email": e, "name": n, "role": r} for e, n, r, _ in DEMO_USERS]
        return {"model": model.name, "demo_accounts": demo if settings.demo_data else [],
                "demo_password": DEMO_PASSWORD if settings.demo_data else None}

    @app.post("/api/session")
    def sign_in(body: SignIn, request: Request, response: Response):
        host = request.client.host if request.client else ""
        email = body.email.strip().lower()
        if failed_by_email.blocked(email) or failed_by_host.blocked(host):
            raise HTTPException(429, "Too many failed attempts. Try again in 15 minutes.")
        result = auth.sign_in(body.email, body.password)
        if not result:
            failed_by_email.add(email)
            failed_by_host.add(host)
            raise HTTPException(401, "That email and password do not match.")
        token, user = result
        response.set_cookie(COOKIE, token, max_age=SESSION_HOURS * 3600, httponly=True,
                            samesite="strict", secure=settings.secure_cookies)
        return {"name": user.name, "role": user.role}

    @app.get("/api/session")
    def who(user: Annotated[User, Depends(signed_in)]):
        return {"name": user.name, "role": user.role}

    @app.delete("/api/session", status_code=204)
    def sign_out(response: Response, supportpilot_session: Annotated[str, Cookie()] = ""):
        auth.sign_out(supportpilot_session)
        response.delete_cookie(COOKIE)

    # --- customer ---

    def config(conversation_id: str) -> dict:
        return {"configurable": {"thread_id": conversation_id}}

    def view(conversation_id: str) -> dict:
        return {"messages": store.transcript(conversation_id),
                "awaiting_approval": [r["id"] for r in store.pending_refunds(conversation_id)]}

    @app.get("/api/orders")
    def orders(user: Customer):
        return [store.get_order(user.customer_id, o["order_id"])
                for o in store.list_orders(user.customer_id)]

    @app.get("/api/conversations")
    def conversations(user: Customer):
        return store.conversations(user.customer_id)

    @app.post("/api/conversations", status_code=201)
    def start(user: Customer):
        return {"conversation_id": store.create_conversation(user.customer_id)}

    @app.get("/api/conversations/{conversation_id}")
    def show(conversation_id: str, user: Customer):
        own(user, conversation_id)
        return view(conversation_id)

    @app.post("/api/conversations/{conversation_id}/messages")
    async def send(conversation_id: str, body: NewMessage, user: Customer):
        own(user, conversation_id)
        if messages.blocked(user.customer_id):
            raise HTTPException(429, "You're sending messages too quickly. Please wait a minute.")
        messages.add(user.customer_id)
        async with locks[conversation_id]:
            if store.pending_refunds(conversation_id):
                raise HTTPException(409, "A refund in this chat is waiting for review.")
            await app.state.agent.ainvoke(
                {"conversation_id": conversation_id, "customer_id": user.customer_id},
                config(conversation_id), context={"incoming": body.text})
        return view(conversation_id)

    # --- staff ---

    @app.get("/api/staff/queue")
    def queue(user: Staff):
        return {"refunds": store.refund_queue(), "tickets": store.escalations()}

    @app.get("/api/staff/summary")
    def summary(user: Staff):
        return store.summary()

    @app.get("/api/staff/conversations/{conversation_id}")
    def read_chat(conversation_id: str, user: Staff):
        store.conversation_customer(conversation_id)
        return view(conversation_id)

    @app.post("/api/staff/refunds/{refund_id}/decision")
    async def decide(refund_id: str, body: RefundDecision, user: Staff):
        cid = store.get_refund(refund_id)["conversation_id"]
        decision = {"refund_id": refund_id, "reviewer": user.label, **body.model_dump()}
        async with locks[cid]:
            if store.get_refund(refund_id)["status"] != "pending":
                raise AlreadyDecided(refund_id)
            state = await app.state.agent.aget_state(config(cid))
            waiting = [r for i in state.interrupts for r in i.value["refund_ids"]]
            if refund_id in waiting:
                await app.state.agent.ainvoke(Command(resume=decision), config(cid))
            else:
                # The turn failed after the request was queued, so no graph is waiting on it.
                refund = await decide_and_pay(store, gateway, **decision)
                store.say(cid, "assistant", decision_message(refund))
        return store.get_refund(refund_id)

    @app.post("/api/staff/refunds/{refund_id}/retry-payment")
    async def retry_payment(refund_id: str, user: Staff):
        cid = store.get_refund(refund_id)["conversation_id"]
        async with locks[cid]:
            if store.get_refund(refund_id)["status"] not in ("approved", "payment_failed"):
                raise AlreadyDecided(refund_id)
            store.log(cid, f"staff:{user.label}", "payment_retried", refund_id=refund_id)
            refund = await pay(store, gateway, refund_id)
            if refund["status"] == "refunded":
                store.say(cid, "assistant", decision_message(refund))
        return refund

    @app.post("/api/staff/tickets/{ticket_id}/resolve", status_code=204)
    def resolve(ticket_id: str, body: TicketReply, user: Staff):
        store.resolve_escalation(ticket_id, user.label, user.name, body.reply)

    @app.get("/api/staff/audit")
    def audit_log(user: Admin):
        entries, broken_at = store.audit_entries()
        for e in entries:
            e["detail"] = json.loads(e["detail"])
        return {"entries": entries, "intact": broken_at is None, "broken_at": broken_at}

    # --- operations and pages ---

    @app.get("/api/health")
    async def health():
        """Checks the database and the MCP tool process."""
        try:
            with store.read() as conn:
                conn.execute("SELECT 1 FROM users LIMIT 1")
            async with asyncio.timeout(3):
                await app.state.tools.send_ping()
        except Exception as e:
            return JSONResponse({"status": "unhealthy", "error": type(e).__name__}, status_code=503)
        return {"status": "ok"}

    def page(name: str):
        return lambda: FileResponse(STATIC / name)

    for path, name in (("/", "chat.html"), ("/staff", "staff.html"), ("/login", "login.html")):
        app.get(path, include_in_schema=False)(page(name))
    app.mount("/static", StaticFiles(directory=STATIC), name="static")
    return app
