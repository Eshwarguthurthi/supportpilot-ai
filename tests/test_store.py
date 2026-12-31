import sqlite3

import pytest

from supportpilot import audit
from supportpilot.refunds import Outcome, Reason
from supportpilot.store import AlreadyDecided, NotFound, Store


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "t.db")
    s.init()
    return s


def request(store, customer="CUST-1", order="ORD-1001", sku="HEADPHONES", reason=Reason.DAMAGED):
    return store.request_refund(store.create_conversation(customer), customer, order, sku, reason)


def test_request_waits_and_cannot_be_duplicated(store):
    _, rid = request(store)
    assert store.get_refund(rid)["status"] == "pending"
    decision, second = request(store)
    assert second is None and decision.codes == ("already_requested",)


def test_approval_pays_once(store):
    _, rid = request(store)
    assert store.decide_refund(rid, True, "Priya", "")["status"] == "approved"
    assert store.record_payment(rid, "REF")["status"] == "refunded"
    with pytest.raises(AlreadyDecided):
        store.decide_refund(rid, True, "Priya", "")
    with pytest.raises(AlreadyDecided):
        store.record_payment(rid, "REF2")
    actions = [e["action"] for e in store.audit_entries()[0]]
    assert actions.count("refund_paid") == 1


def test_rejected_refund_pays_nothing_and_can_be_requested_again(store):
    _, rid = request(store)
    assert store.decide_refund(rid, False, "Priya", "")["status"] == "rejected"
    assert "refund_paid" not in [e["action"] for e in store.audit_entries()[0]]
    assert request(store)[1]


def test_rules_run_again_at_approval(store):
    _, rid = request(store)
    with store.write() as conn:
        conn.execute("UPDATE order_items SET category='gift_card' WHERE sku='HEADPHONES'")
    r = store.decide_refund(rid, True, "Priya", "")
    assert r["status"] == "blocked" and "re-check" in r["note"]


def test_window_is_judged_from_the_request_date(store):
    _, rid = request(store, reason=Reason.CHANGED_MIND)
    with store.write() as conn:  # delivered 31 days ago, requested 2 days ago
        conn.execute("UPDATE orders SET delivered_at=datetime('now','-31 days')||'+00:00' WHERE id='ORD-1001'")
        conn.execute("UPDATE refunds SET requested_at=datetime('now','-2 days')||'+00:00'")
    assert store.decide_refund(rid, True, "Priya", "")["status"] == "approved"


def test_other_customers_orders_are_invisible(store):
    with pytest.raises(NotFound):
        store.get_order("CUST-2", "ORD-1001")
    with pytest.raises(NotFound):
        request(store, customer="CUST-2")


def test_over_limit_is_never_queued(store):
    decision, rid = request(store, "CUST-2", "ORD-2001", "LAPTOP14")
    assert decision.outcome is Outcome.ESCALATE and rid is None


def test_payment_needs_an_approval_first(store):
    _, rid = request(store)
    with pytest.raises(AlreadyDecided):
        store.record_payment(rid, "REF")


def test_old_database_is_refused_not_damaged(tmp_path):
    path = tmp_path / "old.db"
    conn = sqlite3.connect(path)
    conn.execute("CREATE TABLE customers (id TEXT)")
    conn.close()
    with pytest.raises(RuntimeError, match="different version"):
        Store(path).init()


def test_no_sample_data_when_turned_off(tmp_path):
    s = Store(tmp_path / "real.db")
    s.init(demo_data=False)
    with s.read() as conn:
        assert conn.execute("SELECT count(*) FROM users").fetchone()[0] == 0


def test_database_refuses_a_decision_without_a_reviewer(store):
    _, rid = request(store)
    with pytest.raises(sqlite3.IntegrityError), store.write() as conn:
        conn.execute("UPDATE refunds SET status='refunded' WHERE id=?", (rid,))


def test_audit_log_is_append_only_and_tampering_shows(store):
    for i in range(3):
        store.log(None, "system", "test", n=i)
    with pytest.raises(sqlite3.IntegrityError), store.write() as conn:
        conn.execute("DELETE FROM audit_log")
    with store.write() as conn:
        assert audit.verify(conn) is None
        conn.execute("DROP TRIGGER audit_no_update")
        conn.execute("UPDATE audit_log SET actor='someone' WHERE id=2")
        assert audit.verify(conn) == 2
