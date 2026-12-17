"""Model providers."""

from countersign.agent.providers.anthropic import AnthropicProvider
from countersign.agent.providers.openai import OpenAIProvider
from countersign.agent.types import ModelProvider


def provider_for(model: str) -> ModelProvider:
    """Reads the provider's own API key variable: ANTHROPIC_API_KEY or OPENAI_API_KEY."""
    return OpenAIProvider(model) if model.startswith("gpt-") else AnthropicProvider(model)
