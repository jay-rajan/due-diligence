"""The LLM seam. Nothing above it names a vendor."""

from .client import LLMClient, LLMError, LLMResponse, OpenRouterClient, make_llm

__all__ = ["LLMClient", "LLMError", "LLMResponse", "OpenRouterClient", "make_llm"]
