"""Model-agnostic chat model construction.

Agents never import a provider package. They ask for a model here and get a
LangChain `BaseChatModel`; swapping Gemini for OpenAI/Anthropic is a config change.
"""

from typing import Any, Optional, Type, TypeVar

from langchain.chat_models import init_chat_model
from langchain_core.language_models import BaseChatModel
from langchain_core.runnables import RunnableLambda
from pydantic import BaseModel

from app.core.config import settings

T = TypeVar("T", bound=BaseModel)

_API_KEYS = {
    "google_genai": "GEMINI_API_KEY",
    "openai": "OPENAI_API_KEY",
    "anthropic": "ANTHROPIC_API_KEY",
}

# JSON Schema keywords that explode Gemini's constrained-decoding FSM on nested arrays/strings.
# Pydantic still enforces all of these locally via schema.model_validate().
_GEMINI_CONSTRAINT_KEYS = frozenset(
    {
        "minLength",
        "maxLength",
        "minItems",
        "maxItems",
        "minimum",
        "maximum",
        "exclusiveMinimum",
        "exclusiveMaximum",
        "multipleOf",
        "pattern",
        "uniqueItems",
    }
)
_SCHEMA_MAP_KEYS = frozenset({"properties", "$defs", "definitions"})


def _gemini_json_schema(schema: Type[BaseModel]) -> dict[str, Any]:
    """Return a JSON schema safe for Gemini's serving state limit."""

    def _clean(node: Any) -> Any:
        if isinstance(node, list):
            return [_clean(item) for item in node]
        if not isinstance(node, dict):
            return node
        out: dict[str, Any] = {}
        for k, v in node.items():
            if k in _SCHEMA_MAP_KEYS and isinstance(v, dict):
                out[k] = {name: _clean(sub) for name, sub in v.items()}
            elif k not in _GEMINI_CONSTRAINT_KEYS:
                out[k] = _clean(v)
        return out

    return _clean(schema.model_json_schema())


def get_chat_model(
    model: Optional[str] = None,
    provider: Optional[str] = None,
    temperature: Optional[float] = None,
    **kwargs,
) -> BaseChatModel:
    provider = provider or settings.LLM_PROVIDER
    kwargs.setdefault(
        "temperature",
        settings.LLM_TEMPERATURE if temperature is None else temperature,
    )
    key_attr = _API_KEYS.get(provider)
    if key_attr and getattr(settings, key_attr):
        kwargs.setdefault("api_key", getattr(settings, key_attr))
    return init_chat_model(
        model or settings.LLM_MODEL, model_provider=provider, **kwargs
    )


def structured_model(schema: Type[T], **kwargs):
    """Chat model that returns a validated `schema` instance (no manual JSON parsing)."""
    provider = kwargs.get("provider") or settings.LLM_PROVIDER
    model = get_chat_model(**kwargs)
    if provider == "google_genai":
        return model.with_structured_output(_gemini_json_schema(schema)) | RunnableLambda(
            schema.model_validate
        )
    return model.with_structured_output(schema)
