import pytest

from supportpilot.rag import PolicyIndex

INDEX = PolicyIndex()


@pytest.mark.parametrize(("query", "section"), [
    ("How long do I have to return something?", "How long you have to return an item"),
    ("my item arrived broken", "Damaged, defective or wrong items"),
    ("can I return a gift card", "Items that cannot be refunded"),
    ("when will the refund reach my bank", "When a refund arrives"),
    ("express delivery time", "Delivery times"),
    ("where is my tracking number", "Tracking an order"),
    ("is there a warranty on electronics", "Warranty cover"),
    ("parcel marked delivered but not arrived", "Late or missing parcels"),
])
def test_best_match(query, section):
    assert INDEX.search(query)[0]["section"] == section


def test_unrelated_query_returns_nothing():
    assert INDEX.search("quantum chromodynamics") == []


def test_limits_in_documents_come_from_the_rules():
    text = " ".join(c.text for c in INDEX.chunks)
    assert "within 30 days" in text and "₹25,000.00" in text and "{{" not in text
