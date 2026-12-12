"""The deals assistant's message reader without a model, and the checks on AI-worded replies."""

from typing import Any

from paymentsapp.ai.agents import deals_recommender as ai
from paymentsapp.integrations.llm.base import LLMError

WORDS = {"cake", "cupcake", "dessert", "biryani", "coffee", "chocolate"}


def test_reads_food_words_and_limits() -> None:
    request = ai.read_without_model("Craving CAKES and chocolate under ₹200", WORDS, has_history=False)
    assert request.intent == "find" and request.keywords == ["cake", "chocolate"] and request.max_price == 200


def test_cheaper_refines_only_with_history() -> None:
    assert ai.read_without_model("something cheaper", WORDS, has_history=True).intent == "refine"
    assert ai.read_without_model("something cheaper", WORDS, has_history=False).intent == "other"
    assert ai.read_without_model("what's a good mutual fund?", WORDS, has_history=True).intent == "other"


class Model:
    model = "fake"

    def __init__(self, answer: dict[str, Any] | None) -> None:
        self.answer = answer

    async def complete_json(self, *, system: str, user: str, schema: dict[str, Any], name: str) -> dict[str, Any]:
        if self.answer is None:
            raise LLMError("down")
        return self.answer

    async def check(self) -> None:
        return None


FACTS: dict[str, object] = {"wallet_balance": "₹500", "options": [{"item": "Cupcake", "price": "₹120"}]}


async def test_a_reply_with_only_known_figures_is_kept() -> None:
    text, by = await ai.word_reply(Model({"reply": "A cupcake for ₹120 fits your ₹500 wallet."}), FACTS, "T")
    assert by == "ai:fake" and "₹120" in text


async def test_invented_numbers_advice_or_failures_use_the_template() -> None:
    for answer in ({"reply": "Only ₹99 today!"}, {"reply": "x" * 300}, None):
        assert await ai.word_reply(Model(answer), FACTS, "T") == ("T", ai.TEMPLATE)


async def test_the_model_cannot_add_words_outside_the_vocabulary() -> None:
    answer = {
        "intent": "find",
        "keywords": ["cake", "transfer money"],
        "max_price": -5,
        "cheaper": 0,
        "near_me_only": 0,
    }
    request, by = await ai.understand(Model(answer), "cake", None, WORDS)
    assert request.keywords == ["cake"] and request.max_price is None and by == "ai:fake"
