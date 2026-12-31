import pytest

from supportpilot.auth import Auth, RateLimiter, add_user, check_password, hash_password
from supportpilot.store import DEMO_PASSWORD, Store


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "t.db")
    s.init()
    return s


def test_password_hashing():
    a, b = hash_password("correct horse"), hash_password("correct horse")
    assert a != b and "correct" not in a
    assert check_password("correct horse", a) and not check_password("wrong", a)


def test_session_lifecycle(store):
    auth = Auth(store)
    token, user = auth.sign_in(" ASHA@example.com ", DEMO_PASSWORD)
    assert auth.user_for(token) == user and user.customer_id == "CUST-1"
    with store.read() as conn:  # a stolen database does not contain usable tokens
        assert token not in [r[0] for r in conn.execute("SELECT token_hash FROM sessions")]
    auth.sign_out(token)
    assert auth.user_for(token) is None


def test_expired_session_is_refused(store):
    auth = Auth(store)
    token, _ = auth.sign_in("asha@example.com", DEMO_PASSWORD)
    with store.write() as conn:
        conn.execute("UPDATE sessions SET expires_at='2020-01-01'")
    assert auth.user_for(token) is None


@pytest.mark.parametrize(("role", "password", "customer"), [
    ("boss", "long-enough-pw", None), ("staff", "short", None),
    ("customer", "long-enough-pw", None), ("staff", "long-enough-pw", "CUST-1")])
def test_invalid_accounts_are_refused(store, role, password, customer):
    with pytest.raises(ValueError), store.write() as conn:
        add_user(conn, "x@example.com", "X", role, password, customer)


def test_rate_limiter_forgets_old_events():
    now = [0.0]
    limit = RateLimiter(2, 60, clock=lambda: now[0])
    limit.add("a"), limit.add("a")
    assert limit.blocked("a") and not limit.blocked("b")
    now[0] = 61
    assert not limit.blocked("a")
