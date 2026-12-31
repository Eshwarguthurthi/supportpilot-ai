from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from supportpilot.refunds import POLICY, Line, Outcome, Reason, Usage, evaluate

NOW = datetime(2026, 6, 15, 12, tzinfo=UTC)
LINE = Line("delivered", NOW - timedelta(days=5), 1_000_00, 1, "physical", False)


def delivered(days, **kw):
    return replace(LINE, delivered_at=NOW - timedelta(days=days), **kw)


@pytest.mark.parametrize(("line", "reason", "outcome", "code"), [
    (delivered(30), Reason.CHANGED_MIND, Outcome.ELIGIBLE, "eligible"),
    (delivered(30.01), Reason.CHANGED_MIND, Outcome.INELIGIBLE, "window_expired"),
    (delivered(90), Reason.DEFECTIVE, Outcome.ELIGIBLE, "eligible"),
    (delivered(90.01), Reason.DEFECTIVE, Outcome.INELIGIBLE, "window_expired"),
    (delivered(5, final_sale=True), Reason.CHANGED_MIND, Outcome.INELIGIBLE, "final_sale"),
    (delivered(5, final_sale=True), Reason.DAMAGED, Outcome.ELIGIBLE, "eligible"),
    (delivered(5, category="gift_card"), Reason.DAMAGED, Outcome.INELIGIBLE, "non_refundable_category"),
    (replace(LINE, order_status="shipped", delivered_at=None), Reason.DAMAGED, Outcome.INELIGIBLE, "not_delivered"),
    (replace(LINE, unit_price=POLICY.max_refund), Reason.DAMAGED, Outcome.ELIGIBLE, "eligible"),
    (replace(LINE, unit_price=POLICY.max_refund + 1), Reason.DAMAGED, Outcome.ESCALATE, "over_refund_limit"),
])
def test_rules(line, reason, outcome, code):
    d = evaluate(line, reason, NOW, Usage())
    assert (d.outcome, d.codes) == (outcome, (code,))


@pytest.mark.parametrize(("usage", "outcome", "code"), [
    (Usage(line_already_refunded=True), Outcome.INELIGIBLE, "already_requested"),
    (Usage(customer_refunds_in_period=2), Outcome.ELIGIBLE, "eligible"),
    (Usage(customer_refunds_in_period=3), Outcome.ESCALATE, "customer_limit"),
    (Usage(store_total_today=POLICY.max_daily_total - 1_000_00), Outcome.ELIGIBLE, "eligible"),
    (Usage(store_total_today=POLICY.max_daily_total - 999_99), Outcome.ESCALATE, "daily_limit"),
])
def test_limits(usage, outcome, code):
    d = evaluate(LINE, Reason.DAMAGED, NOW, usage)
    assert (d.outcome, d.codes) == (outcome, (code,))


def test_amount_covers_quantity():
    assert evaluate(replace(LINE, quantity=3), Reason.DAMAGED, NOW, Usage()).amount == 3_000_00
