"""Provider abstraction for LLM calls with retries, timeouts, and structured validation."""
import asyncio
import json
import re
import time
from abc import ABC, abstractmethod
from typing import Any, Callable, Dict, List, Optional, Tuple, Type, TypeVar

import httpx
import structlog
from pydantic import BaseModel, Field, ValidationError

from backend.config import Settings, get_settings

logger = structlog.get_logger(__name__)

SchemaT = TypeVar("SchemaT", bound=BaseModel)

_JSON_BLOCK_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL)


class ToolSelectionPlan(BaseModel):
    """Structured tool-selection and routing decision returned by an LLM."""

    selected_tools: List[str] = Field(default_factory=list)
    rationale: str = ""
    needs_reassessment: bool = False
    additional_query: Optional[str] = None


class LLMResponse(BaseModel):
    """Metadata and payload from an LLM invocation."""

    content: str = ""
    parsed: Optional[Dict[str, Any]] = None
    provider: str
    model: str
    tokens_in: int = 0
    tokens_out: int = 0
    latency_ms: float = 0.0
    used_fallback: bool = False
    error: Optional[str] = None


def _extract_json_object(raw_text: str) -> Dict[str, Any]:
    """Extract and parse a JSON object from raw LLM output (including fenced blocks)."""
    text = raw_text.strip()
    match = _JSON_BLOCK_RE.search(text)
    if match:
        text = match.group(1)
    else:
        start = text.find("{")
        end = text.rfind("}")
        if start != -1 and end != -1 and end > start:
            text = text[start : end + 1]
    data = json.loads(text)
    if not isinstance(data, dict):
        raise ValueError("LLM response JSON must be an object")
    return data


class LLMProvider(ABC):
    """Abstract base class for local and remote LLM providers."""

    provider_name: str = "base"

    def __init__(self, model: str, timeout_seconds: float = 30.0, max_retries: int = 2):
        self.model = model
        self.timeout_seconds = timeout_seconds
        self.max_retries = max_retries

    @abstractmethod
    async def _raw_chat(self, system_prompt: str, user_prompt: str) -> Tuple[str, int, int]:
        """Execute one raw chat completion request returning (text, tokens_in, tokens_out)."""

    async def generate_structured(
        self,
        system_prompt: str,
        user_prompt: str,
        schema: Type[SchemaT],
    ) -> Tuple[Optional[SchemaT], LLMResponse]:
        """Call the LLM with retries and validate output against a Pydantic schema."""
        start = time.perf_counter()
        last_error: Optional[str] = None
        total_in = 0
        total_out = 0

        for attempt in range(self.max_retries + 1):
            try:
                raw_text, tok_in, tok_out = await self._raw_chat(system_prompt, user_prompt)
                total_in += tok_in
                total_out += tok_out
                parsed_dict = _extract_json_object(raw_text)
                validated = schema.model_validate(parsed_dict)
                latency_ms = round((time.perf_counter() - start) * 1000, 2)
                return validated, LLMResponse(
                    content=raw_text,
                    parsed=parsed_dict,
                    provider=self.provider_name,
                    model=self.model,
                    tokens_in=total_in,
                    tokens_out=total_out,
                    latency_ms=latency_ms,
                )
            except (httpx.HTTPError, json.JSONDecodeError, ValidationError, ValueError) as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                logger.warning(
                    "LLM structured call attempt failed",
                    provider=self.provider_name,
                    model=self.model,
                    attempt=attempt + 1,
                    error=last_error,
                )
                if attempt < self.max_retries:
                    await asyncio.sleep(0.25 * (attempt + 1))

        latency_ms = round((time.perf_counter() - start) * 1000, 2)
        return None, LLMResponse(
            provider=self.provider_name,
            model=self.model,
            tokens_in=total_in,
            tokens_out=total_out,
            latency_ms=latency_ms,
            used_fallback=True,
            error=last_error,
        )

    async def select_tools(
        self,
        agent_role: str,
        context_summary: str,
        available_tools: List[Dict[str, Any]],
    ) -> Tuple[Optional[ToolSelectionPlan], LLMResponse]:
        """Ask the LLM to select from permitted tools and filter out unknown tool names."""
        allowed_names = {tool["name"] for tool in available_tools}
        system_prompt = (
            f"You are the {agent_role}. Choose which permitted tools to invoke next "
            "and return strictly valid JSON matching ToolSelectionPlan: "
            '{"selected_tools": ["..."], "rationale": "...", "needs_reassessment": false, "additional_query": null}. '
            "Only choose tool names from the provided available_tools list."
        )
        user_prompt = (
            f"Available Tools:\n{json.dumps(available_tools, indent=2)}\n\n"
            f"Context:\n{context_summary}"
        )
        plan, meta = await self.generate_structured(system_prompt, user_prompt, ToolSelectionPlan)
        if plan is not None:
            plan.selected_tools = [t for t in plan.selected_tools if t in allowed_names]
        return plan, meta


class OllamaLLMProvider(LLMProvider):
    """Local Ollama provider using /api/chat JSON mode."""

    provider_name = "ollama"

    def __init__(
        self,
        base_url: str = "http://localhost:11434",
        model: str = "llama3.2:3b",
        timeout_seconds: float = 30.0,
        max_retries: int = 2,
    ):
        super().__init__(model=model, timeout_seconds=timeout_seconds, max_retries=max_retries)
        self.base_url = base_url.rstrip("/")

    async def _raw_chat(self, system_prompt: str, user_prompt: str) -> Tuple[str, int, int]:
        payload = {
            "model": self.model,
            "stream": False,
            "format": "json",
            "options": {"temperature": 0.0},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
            resp = await client.post(f"{self.base_url}/api/chat", json=payload)
            resp.raise_for_status()
            data = resp.json()
        text = data.get("message", {}).get("content", "")
        tokens_in = int(data.get("prompt_eval_count") or 0)
        tokens_out = int(data.get("eval_count") or 0)
        return text, tokens_in, tokens_out


class OpenAILLMProvider(LLMProvider):
    """Optional OpenAI-compatible provider configured via env."""

    provider_name = "openai"

    def __init__(
        self,
        api_key: str,
        model: str = "gpt-4o-mini",
        base_url: str = "https://api.openai.com/v1",
        timeout_seconds: float = 30.0,
        max_retries: int = 2,
    ):
        super().__init__(model=model, timeout_seconds=timeout_seconds, max_retries=max_retries)
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")

    async def _raw_chat(self, system_prompt: str, user_prompt: str) -> Tuple[str, int, int]:
        if not self.api_key:
            raise ValueError("OPENAI_API_KEY is not configured")
        headers = {"Authorization": f"Bearer {self.api_key}"}
        payload = {
            "model": self.model,
            "temperature": 0.0,
            "response_format": {"type": "json_object"},
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
        }
        async with httpx.AsyncClient(timeout=self.timeout_seconds) as client:
            resp = await client.post(
                f"{self.base_url}/chat/completions", headers=headers, json=payload
            )
            resp.raise_for_status()
            data = resp.json()
        text = data["choices"][0]["message"]["content"]
        usage = data.get("usage", {})
        return text, int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0)


class MockLLMProvider(LLMProvider):
    """Deterministic test provider returning scripted outputs or triggering fallback."""

    provider_name = "mock"

    def __init__(
        self,
        canned_response: Optional[str] = None,
        should_fail: bool = False,
        model: str = "mock-local",
        canned_responses: Optional[List[str]] = None,
        responder: Optional[Callable[[str, str], str]] = None,
    ):
        super().__init__(model=model, timeout_seconds=1.0, max_retries=0)
        self.canned_response = canned_response
        self.canned_responses = list(canned_responses) if canned_responses else []
        self.responder = responder
        self.should_fail = should_fail
        self.call_history: List[Tuple[str, str]] = []

    async def _raw_chat(self, system_prompt: str, user_prompt: str) -> Tuple[str, int, int]:
        self.call_history.append((system_prompt, user_prompt))
        if self.should_fail:
            raise ValueError("Mock provider configured for deterministic fallback")
        if self.responder is not None:
            reply = self.responder(system_prompt, user_prompt)
            return reply, max(1, len(user_prompt) // 4), max(1, len(reply) // 4)
        if self.canned_responses:
            reply = self.canned_responses.pop(0)
            return reply, max(1, len(user_prompt) // 4), max(1, len(reply) // 4)
        if self.canned_response is None:
            raise ValueError("Mock provider configured for deterministic fallback")
        return self.canned_response, max(1, len(user_prompt) // 4), max(1, len(self.canned_response) // 4)


def get_llm_provider(settings: Optional[Settings] = None) -> LLMProvider:
    """Instantiate the configured LLM provider (defaults to local Ollama)."""
    cfg = settings or get_settings()
    provider_key = cfg.llm_provider.lower().strip()
    if provider_key == "openai" and cfg.openai_api_key:
        return OpenAILLMProvider(
            api_key=cfg.openai_api_key,
            model=cfg.openai_model,
            timeout_seconds=cfg.llm_timeout_seconds,
            max_retries=cfg.llm_max_retries,
        )
    if provider_key == "mock":
        return MockLLMProvider(should_fail=True)
    return OllamaLLMProvider(
        base_url=cfg.ollama_base_url,
        model=cfg.ollama_model,
        timeout_seconds=cfg.llm_timeout_seconds,
        max_retries=cfg.llm_max_retries,
    )
