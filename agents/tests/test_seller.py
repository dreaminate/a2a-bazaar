"""The seller's A2A server surface: card shape and streaming capability."""

from __future__ import annotations

from bazaar_agents.seller import build_agent_card
from bazaar_agents.skills import SELLER_BY_KEY


def test_agent_card_advertises_streaming() -> None:
    spec = SELLER_BY_KEY["word-counter"]
    card = build_agent_card(spec, "http://seller-word-counter:9001/")
    assert card.capabilities.streaming is True
    assert card.supported_interfaces[0].url == "http://seller-word-counter:9001/"
    assert card.skills[0].id == spec.skill_id
