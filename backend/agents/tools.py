"""Orchestrator-controlled tool registry with access control, schema validation, and execution limits."""
import inspect
import time
from typing import Any, Callable, Dict, List, Optional, Set, Tuple, Type

import structlog
from pydantic import BaseModel, Field

from backend.utils.masking import redact_pii_in_text

logger = structlog.get_logger(__name__)


class ToolAccessError(PermissionError):
    """Raised when an agent attempts to invoke a tool it is not permitted to access."""


class ToolLimitExceededError(RuntimeError):
    """Raised when tool invocations exceed the orchestrator's configured execution budget."""


class ToolCallRecord(BaseModel):
    """Auditable record of a single tool invocation."""

    tool_name: str
    agent_name: str
    arguments_summary: Dict[str, Any] = Field(default_factory=dict)
    result_summary: str = ""
    status: str = "success"  # success | denied | error | limit_exceeded
    latency_ms: float = Field(default=0.0, ge=0.0)
    error: Optional[str] = None


class AgentTool:
    """Registered callable tool with parameter schema and allowed-agent ACL."""

    def __init__(
        self,
        name: str,
        description: str,
        allowed_agents: Set[str],
        parameters_schema: Type[BaseModel],
        handler: Callable[..., Any],
        max_calls_per_run: Optional[int] = None,
    ):
        self.name = name
        self.description = description
        self.allowed_agents = set(allowed_agents)
        self.parameters_schema = parameters_schema
        self.handler = handler
        self.max_calls_per_run = max_calls_per_run


def _sanitize_summary(data: Dict[str, Any]) -> Dict[str, Any]:
    sanitized: Dict[str, Any] = {}
    for k, v in data.items():
        if isinstance(v, str):
            sanitized[k] = redact_pii_in_text(v)[:200]
        elif isinstance(v, (int, float, bool)) or v is None:
            sanitized[k] = v
        elif isinstance(v, list):
            sanitized[k] = f"list(len={len(v)})"
        elif isinstance(v, dict):
            sanitized[k] = f"dict(keys={list(v.keys())[:6]})"
        else:
            sanitized[k] = type(v).__name__
    return sanitized


class ToolRegistry:
    """Centralized tool registry enforcing agent permissions and call budgets."""

    def __init__(self, max_total_calls_per_run: int = 20):
        self.max_total_calls_per_run = max_total_calls_per_run
        self._tools: Dict[str, AgentTool] = {}
        self._call_counts: Dict[str, int] = {}
        self._total_calls: int = 0
        self.call_log: List[ToolCallRecord] = []

    def register(self, tool: AgentTool) -> None:
        """Register an AgentTool under its unique name."""
        self._tools[tool.name] = tool

    def reset_run_counters(self) -> None:
        """Reset per-run tool call counters and call log before an orchestrator run."""
        self._call_counts.clear()
        self._total_calls = 0
        self.call_log.clear()

    def list_tools_for_agent(self, agent_name: str) -> List[Dict[str, Any]]:
        """Return tool metadata and JSON schemas visible to the specified agent."""
        visible: List[Dict[str, Any]] = []
        for tool in self._tools.values():
            if agent_name in tool.allowed_agents:
                visible.append(
                    {
                        "name": tool.name,
                        "description": tool.description,
                        "parameters_schema": tool.parameters_schema.model_json_schema(),
                    }
                )
        return visible

    async def invoke(
        self,
        tool_name: str,
        agent_name: str,
        arguments: Dict[str, Any],
    ) -> Tuple[Any, ToolCallRecord]:
        """Validate access, budget, and parameters, then execute the tool and record trace."""
        arg_summary = _sanitize_summary(arguments)

        if tool_name not in self._tools:
            rec = ToolCallRecord(
                tool_name=tool_name,
                agent_name=agent_name,
                arguments_summary=arg_summary,
                status="error",
                error=f"Unknown tool '{tool_name}'",
            )
            self.call_log.append(rec)
            raise KeyError(f"Unknown tool '{tool_name}'")

        tool = self._tools[tool_name]
        if agent_name not in tool.allowed_agents:
            rec = ToolCallRecord(
                tool_name=tool_name,
                agent_name=agent_name,
                arguments_summary=arg_summary,
                status="denied",
                error=f"Agent '{agent_name}' is not permitted to invoke '{tool_name}'",
            )
            self.call_log.append(rec)
            logger.warning("Tool access denied", tool=tool_name, agent=agent_name)
            raise ToolAccessError(rec.error)

        if self._total_calls >= self.max_total_calls_per_run:
            rec = ToolCallRecord(
                tool_name=tool_name,
                agent_name=agent_name,
                arguments_summary=arg_summary,
                status="limit_exceeded",
                error=f"Exceeded max total tool calls ({self.max_total_calls_per_run})",
            )
            self.call_log.append(rec)
            raise ToolLimitExceededError(rec.error)

        per_tool_count = self._call_counts.get(tool_name, 0)
        if tool.max_calls_per_run is not None and per_tool_count >= tool.max_calls_per_run:
            rec = ToolCallRecord(
                tool_name=tool_name,
                agent_name=agent_name,
                arguments_summary=arg_summary,
                status="limit_exceeded",
                error=f"Tool '{tool_name}' exceeded max_calls_per_run ({tool.max_calls_per_run})",
            )
            self.call_log.append(rec)
            raise ToolLimitExceededError(rec.error)

        t0 = time.perf_counter()
        self._total_calls += 1
        self._call_counts[tool_name] = per_tool_count + 1

        try:
            validated_args = tool.parameters_schema.model_validate(arguments)
            result = tool.handler(validated_args)
            if inspect.isawaitable(result):
                result = await result

            latency_ms = round((time.perf_counter() - t0) * 1000, 2)
            if isinstance(result, BaseModel):
                summary_str = f"{type(result).__name__}"
            elif isinstance(result, list):
                summary_str = f"list(len={len(result)})"
            elif isinstance(result, dict):
                summary_str = f"dict(keys={list(result.keys())[:6]})"
            else:
                summary_str = redact_pii_in_text(str(result))[:160]

            rec = ToolCallRecord(
                tool_name=tool_name,
                agent_name=agent_name,
                arguments_summary=arg_summary,
                result_summary=summary_str,
                status="success",
                latency_ms=latency_ms,
            )
            self.call_log.append(rec)
            return result, rec
        except Exception as exc:
            latency_ms = round((time.perf_counter() - t0) * 1000, 2)
            rec = ToolCallRecord(
                tool_name=tool_name,
                agent_name=agent_name,
                arguments_summary=arg_summary,
                status="error",
                latency_ms=latency_ms,
                error=f"{type(exc).__name__}: {exc}",
            )
            self.call_log.append(rec)
            raise
