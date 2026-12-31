"""End to end: HTTP, a real MCP subprocess over stdio, LangGraph and SQLite."""

import pytest
from fastapi.testclient import TestClient

from supportpilot.api import create_app
from supportpilot.config import Settings
from supportpilot.refunds import Reason
from supportpilot.store import DEMO_PASSWORD, Store


class Gateway:
    """Records payments, and fails while `down` is set."""

    def __init__(self):
        self.down, self.calls = False, []

    async def refund(self, *, idempotency_key, order_id, amount):
        self.calls.append((idempotency_key, order_id, amount))
        if self.down:
            raise ConnectionError("provider is down")
        return f"PAY-{idempotency_key}"


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    store, gateway = Store(tmp_path_factory.mktemp("db") / "api.db"), Gateway()
    app = create_app(Settings(db_path=store.path, llm="demo", messages_per_minute=1000), gateway)
    with TestClient(app) as main:
        clients = {}
        for name in ("asha", "daniel", "mei", "staff", "admin"):
            # Shares the running app but has its own cookies.
            c = clients[name] = TestClient(app)
            c.portal = main.portal
            r = c.post("/api/session", json={"email": f"{name}@example.com", "password": DEMO_PASSWORD})
            assert r.status_code == 200
        yield clients | {"store": store, "gateway": gateway, "app": app, "nobody": main}


def chat(client, *texts):
    cid = client.post("/api/conversations").json()["conversation_id"]
    for t in texts:
        r = client.post(f"/api/conversations/{cid}/messages", json={"text": t})
        assert r.status_code == 200, r.text
    return cid, r.json()


def last(view):
    return view["messages"][-1]["text"]


def decide(env, rid, approve):
    return env["staff"].post(f"/api/staff/refunds/{rid}/decision", json={"approve": approve})


def test_refund_is_paid_only_after_approval(env):
    asha = env["asha"]
    cid, view = chat(asha, "I want a refund", "ORD-1001", "headphones", "they stopped working")
    [rid] = view["awaiting_approval"]
    assert env["gateway"].calls == []
    assert asha.post(f"/api/conversations/{cid}/messages", json={"text": "hi"}).status_code == 409
    done = decide(env, rid, True).json()
    assert done["status"] == "refunded" and done["reviewer"].startswith("Priya Nair")
    assert decide(env, rid, True).status_code == 409
    assert env["gateway"].calls == [(rid, "ORD-1001", 4_999_00)]
    after = asha.get(f"/api/conversations/{cid}").json()
    assert after["awaiting_approval"] == [] and "was approved" in last(after)
    r = asha.post(f"/api/conversations/{cid}/messages", json={"text": "where is ORD-1002"})
    assert "shipped" in last(r.json())


def test_failed_payment_can_be_retried_with_the_same_key(env):
    cid, view = chat(env["asha"], "refund ORD-1001, the phone case is damaged")
    [rid] = view["awaiting_approval"]
    env["gateway"].calls.clear()
    env["gateway"].down = True
    try:
        assert decide(env, rid, True).json()["status"] == "payment_failed"
        assert "has not gone through" in last(env["asha"].get(f"/api/conversations/{cid}").json())
    finally:
        env["gateway"].down = False
    retry = f"/api/staff/refunds/{rid}/retry-payment"
    assert env["asha"].post(retry).status_code == 403
    assert env["staff"].post(retry).json()["status"] == "refunded"
    assert env["staff"].post(retry).status_code == 409
    assert [c[0] for c in env["gateway"].calls] == [rid, rid]
    assert "Good news" in last(env["asha"].get(f"/api/conversations/{cid}").json())


def test_second_refund_does_not_reuse_the_first_reason(env):
    cid, view = chat(env["mei"], "refund ORD-3001, the kettle is defective")
    assert decide(env, view["awaiting_approval"][0], False).json()["status"] == "rejected"
    assert "did not approve" in last(env["mei"].get(f"/api/conversations/{cid}").json())
    r = env["mei"].post(f"/api/conversations/{cid}/messages", json={"text": "refund ORD-3001 again"})
    assert "reason" in last(r.json()) and not r.json()["awaiting_approval"]


def test_expired_window_is_refused(env):
    _, view = chat(env["asha"], "refund ORD-1003, I changed my mind")
    assert "can't be refunded" in last(view) and not view["awaiting_approval"]


def test_ticket_reply_reaches_the_customer(env):
    cid, view = chat(env["daniel"], "refund ORD-2001, the laptop is faulty")
    ticket = env["staff"].get("/api/staff/queue").json()["tickets"][0]
    assert ticket["id"] in last(view) and not view["awaiting_approval"]
    url = f"/api/staff/tickets/{ticket['id']}/resolve"
    assert env["staff"].post(url, json={"reply": "We'll collect it tomorrow."}).status_code == 204
    assert env["staff"].post(url, json={"reply": "Again"}).status_code == 409
    message = env["daniel"].get(f"/api/conversations/{cid}").json()["messages"][-1]
    assert (message["role"], message["author"]) == ("staff", "Priya Nair")


def test_policy_answer_cites_its_source(env):
    _, view = chat(env["asha"], "How long do I have to return something?")
    assert "30 days" in last(view) and "How long you have to return" in last(view)


def test_decision_still_works_if_no_graph_is_waiting(env):
    cid, _ = chat(env["daniel"], "hello")
    _, rid = env["store"].request_refund(cid, "CUST-2", "ORD-2002", "RAINJACKET", Reason.DAMAGED)
    assert decide(env, rid, True).json()["status"] == "refunded"
    assert "was approved" in last(env["daniel"].get(f"/api/conversations/{cid}").json())


def test_customers_cannot_see_each_others_chats_or_orders(env):
    cid, _ = chat(env["asha"], "hello")
    assert env["mei"].get(f"/api/conversations/{cid}").status_code == 404
    assert env["mei"].post(f"/api/conversations/{cid}/messages", json={"text": "hi"}).status_code == 404
    assert cid not in [c["id"] for c in env["mei"].get("/api/conversations").json()]
    assert {o["order_id"] for o in env["mei"].get("/api/orders").json()} == {"ORD-3001", "ORD-3002"}


@pytest.mark.parametrize(("path", "allowed"), [
    ("/api/orders", {"asha"}), ("/api/conversations", {"asha"}),
    ("/api/staff/queue", {"staff", "admin"}), ("/api/staff/summary", {"staff", "admin"}),
    ("/api/staff/audit", {"admin"})])
def test_roles(env, path, allowed):
    assert env["nobody"].get(path).status_code == 401
    for who in ("asha", "staff", "admin"):
        assert env[who].get(path).status_code == (200 if who in allowed else 403), who


def test_customers_cannot_decide_refunds(env):
    for who, code in (("nobody", 401), ("asha", 403)):
        r = env[who].post("/api/staff/refunds/RF-1/decision", json={"approve": True})
        assert r.status_code == code


def test_repeated_wrong_passwords_are_locked_out(env):
    body = {"email": "target@example.com", "password": "wrong"}
    codes = [env["nobody"].post("/api/session", json=body).status_code for _ in range(6)]
    assert codes == [401] * 5 + [429]


def test_session_cookie_is_protected(env):
    r = env["nobody"].post("/api/session", json={"email": "mei@example.com", "password": DEMO_PASSWORD})
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie
    env["nobody"].delete("/api/session")
    assert env["nobody"].get("/api/session").status_code == 401


def test_message_rate_limit(tmp_path):
    settings = Settings(db_path=tmp_path / "r.db", llm="demo", messages_per_minute=1)
    with TestClient(create_app(settings)) as c:
        c.post("/api/session", json={"email": "asha@example.com", "password": DEMO_PASSWORD})
        cid, _ = chat(c, "hello")
        assert c.post(f"/api/conversations/{cid}/messages", json={"text": "hi"}).status_code == 429


def test_personal_data_is_never_written_to_disk(env):
    chat(env["asha"], "hello, my email is secret-person@example.com")
    for f in env["store"].path.parent.iterdir():
        assert b"secret-person" not in f.read_bytes(), f.name


def test_bad_requests(env):
    assert env["asha"].get("/api/conversations/nope").status_code == 404
    cid = env["asha"].post("/api/conversations").json()["conversation_id"]
    for text in ("   ", "x" * 2001):
        r = env["asha"].post(f"/api/conversations/{cid}/messages", json={"text": text})
        assert r.status_code == 422


def test_health_and_pages(env):
    assert env["nobody"].get("/api/health").json() == {"status": "ok"}
    for path in ("/", "/staff", "/login"):
        r = env["nobody"].get(path)
        assert r.status_code == 200 and "default-src 'self'" in r.headers["content-security-policy"]


def test_audit_chain_is_intact_after_everything(env):
    body = env["admin"].get("/api/staff/audit").json()
    assert body["intact"]
    assert {"refund_paid", "refund_rejected", "payment_failed", "payment_retried", "ticket_resolved",
            "sign_in_failed"} <= {e["action"] for e in body["entries"]}
