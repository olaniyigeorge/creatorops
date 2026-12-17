from pydantic import BaseModel, Field, ValidationError
import pytest
from langchain_core.runnables import RunnableLambda

from app.llm import factory
from app.schemas.strategy import CalendarProposal, NicheProposal


def _collect_schema_keys(node) -> set[str]:
    keys: set[str] = set()
    if isinstance(node, list):
        for item in node:
            keys |= _collect_schema_keys(item)
    elif isinstance(node, dict):
        for k, v in node.items():
            if k in {"properties", "$defs", "definitions"} and isinstance(v, dict):
                for sub in v.values():
                    keys |= _collect_schema_keys(sub)
            else:
                keys.add(k)
                keys |= _collect_schema_keys(v)
    return keys


def test_gemini_json_schema_strips_fsm_constraints_recursively():
    for schema in (CalendarProposal, NicheProposal):
        sanitized = factory._gemini_json_schema(schema)
        keys = _collect_schema_keys(sanitized)
        assert keys.isdisjoint(factory._GEMINI_CONSTRAINT_KEYS)
        assert "properties" in sanitized
        assert "$defs" in sanitized


def test_gemini_json_schema_preserves_property_named_like_constraint():
    class Tricky(BaseModel):
        pattern: str = Field(min_length=1, max_length=20)
        minimum: int = Field(ge=0, le=10)

    sanitized = factory._gemini_json_schema(Tricky)
    assert set(sanitized["properties"]) == {"pattern", "minimum"}
    assert "minLength" not in sanitized["properties"]["pattern"]
    assert "minimum" not in sanitized["properties"]["minimum"]


def test_structured_model_uses_sanitized_schema_and_validates_locally_for_gemini(monkeypatch):
    captured = {}

    class FakeModel:
        def with_structured_output(self, schema):
            captured["schema"] = schema
            return RunnableLambda(lambda x: x)

    monkeypatch.setattr(factory, "get_chat_model", lambda **kw: FakeModel())

    chain = factory.structured_model(CalendarProposal, provider="google_genai")
    assert isinstance(captured["schema"], dict)
    assert _collect_schema_keys(captured["schema"]).isdisjoint(factory._GEMINI_CONSTRAINT_KEYS)

    result = chain.invoke({"ideas": [{"title": "How DNS Works"}]})
    assert isinstance(result, CalendarProposal)
    assert result.ideas[0].title == "How DNS Works"

    # Pydantic validation still enforces length limits locally.
    with pytest.raises(ValidationError):
        chain.invoke({"ideas": [{"title": "x" * 101}]})


def test_structured_model_passes_pydantic_class_for_other_providers(monkeypatch):
    captured = {}

    class FakeModel:
        def with_structured_output(self, schema):
            captured["schema"] = schema
            return RunnableLambda(lambda x: x)

    monkeypatch.setattr(factory, "get_chat_model", lambda **kw: FakeModel())

    factory.structured_model(CalendarProposal, provider="openai")
    assert captured["schema"] is CalendarProposal
