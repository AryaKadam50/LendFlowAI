"""Typed base class and rich execution trace model for LendFlow AI agents."""
import time
from abc import ABC, abstractmethod
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Generic, List, Optional, TypeVar

import structlog
from pydantic import BaseModel, Field

from backend.agents.tools import ToolCallRecord, ToolRegistry
from backend.llm.provider import LLMProvider, LLMResponse

InputT = TypeVar("InputT", bound=BaseModel)
OutputT = TypeVar("OutputT", bound=BaseModel)


class AgentExecutionTrace(BaseModel):
    """Structured execution record persisted per agent step."""

    agent_name: str
    step_index: int = Field(default=0, ge=0)
    started_at: datetime
    completed_at: datetime
    latency_ms: float = Field(ge=0.0)
    status: str = "completed"
    tokens_in: int = 0
    tokens_out: int = 0
    used_fallback: bool = False
    tool_calls: List[ToolCallRecord] = Field(default_factory=list)
    input_summary: Dict[str, Any] = Field(default_factory=dict)
    output_summary: Dict[str, Any] = Field(default_factory=dict)
    reasoning_summary: str = ""
    error: Optional[str] = None
    errors: List[str] = Field(default_factory=list)


class TypedBaseAgent(ABC, Generic[InputT, OutputT]):
    """Generic typed agent with prompt loading, controlled tool calls, and trace recording."""

    name: str
    prompt_path: Optional[Path] = None

    def __init__(
        self,
        llm_provider: Optional[LLMProvider] = None,
        tool_registry: Optional[ToolRegistry] = None,
    ):
        self.llm_provider = llm_provider
        self.tool_registry = tool_registry
        self.logger = structlog.get_logger(__name__).bind(agent=self.name)
        self.last_trace: Optional[AgentExecutionTrace] = None
        self._step_tool_calls: List[ToolCallRecord] = []
        self._step_tokens_in: int = 0
        self._step_tokens_out: int = 0
        self._step_used_fallback: bool = False
        self._step_errors: List[str] = []

    def load_prompt(self) -> str:
        """Load the agent's prompt markdown file if configured."""
        if self.prompt_path and self.prompt_path.exists():
            return self.prompt_path.read_text(encoding="utf-8").strip()
        return ""

    def record_llm_usage(self, meta: LLMResponse) -> None:
        """Accumulate token counts and fallback flags from an LLMProvider call."""
        self._step_tokens_in += meta.tokens_in
        self._step_tokens_out += meta.tokens_out
        if meta.used_fallback:
            self._step_used_fallback = True
        if meta.error:
            self._step_errors.append(meta.error)

    async def call_tool(self, tool_name: str, arguments: Dict[str, Any]) -> Any:
        """Invoke an orchestrator-registered tool under this agent's identity."""
        if self.tool_registry is None:
            raise RuntimeError(f"Agent '{self.name}' has no ToolRegistry configured")
        result, rec = await self.tool_registry.invoke(
            tool_name=tool_name,
            agent_name=self.name,
            arguments=arguments,
        )
        self._step_tool_calls.append(rec)
        return result

    def summarize_input(self, payload: InputT) -> Dict[str, Any]:
        """Override in subclasses to emit concise, PII-safe input trace metadata."""
        return {"payload_type": type(payload).__name__}

    def summarize_output(self, output: OutputT) -> Dict[str, Any]:
        """Override in subclasses to emit concise output trace metadata."""
        return {"output_type": type(output).__name__}

    def summarize_reasoning(self, output: OutputT) -> str:
        """Override in subclasses to capture concise reasoning summary."""
        return f"{self.name} completed {type(output).__name__}."

    @abstractmethod
    async def execute(self, payload: InputT) -> OutputT:
        """Run agent business logic on validated input schema."""

    async def run(self, payload: InputT, step_index: int = 0) -> OutputT:
        """Execute the agent and capture full structured trace metadata."""
        started = datetime.now(timezone.utc)
        t0 = time.perf_counter()
        self._step_tool_calls = []
        self._step_tokens_in = 0
        self._step_tokens_out = 0
        self._step_used_fallback = False
        self._step_errors = []
        in_summary = self.summarize_input(payload)

        try:
            output = await self.execute(payload)
            elapsed_ms = round((time.perf_counter() - t0) * 1000, 2)
            self.last_trace = AgentExecutionTrace(
                agent_name=self.name,
                step_index=step_index,
                started_at=started,
                completed_at=datetime.now(timezone.utc),
                latency_ms=elapsed_ms,
                status="completed",
                tokens_in=self._step_tokens_in,
                tokens_out=self._step_tokens_out,
                used_fallback=self._step_used_fallback,
                tool_calls=list(self._step_tool_calls),
                input_summary=in_summary,
                output_summary=self.summarize_output(output),
                reasoning_summary=self.summarize_reasoning(output),
                errors=list(self._step_errors),
            )
            self.logger.info("Agent run completed", latency_ms=elapsed_ms)
            return output
        except Exception as exc:
            elapsed_ms = round((time.perf_counter() - t0) * 1000, 2)
            err_msg = f"{type(exc).__name__}: {exc}"
            all_errors = list(self._step_errors) + [err_msg]
            self.last_trace = AgentExecutionTrace(
                agent_name=self.name,
                step_index=step_index,
                started_at=started,
                completed_at=datetime.now(timezone.utc),
                latency_ms=elapsed_ms,
                status="failed",
                tokens_in=self._step_tokens_in,
                tokens_out=self._step_tokens_out,
                used_fallback=self._step_used_fallback,
                tool_calls=list(self._step_tool_calls),
                input_summary=in_summary,
                output_summary={},
                reasoning_summary=f"Execution failed: {err_msg}",
                error=err_msg,
                errors=all_errors,
            )
            self.logger.error("Agent run failed", latency_ms=elapsed_ms, error=err_msg)
            raise
