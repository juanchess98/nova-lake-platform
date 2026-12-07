"""Agents that answer business questions through the NovaLake MCP server (Module 10, ADR-022).

- ``baseline``: calls ``query_metric`` with the question's reference arguments (no LLM). It must answer every
  question: a self-test of the semantic layer, the tool, and the questions.
- ``claude``: Claude Code in headless mode with only the novalake read tools, in an empty directory. It finds
  the measure itself (``list_metrics``) and must report the ``query_metric`` arguments behind its answer.
"""

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any, Dict

from evals.agents import ClaudeCodeAgent, MCPEndpoint, _call
from evals.metrics import MetricAnswer, MetricQuestion, query_rows_map

PROMPT = """\
You are a data analyst at NovaLake, an online retailer. A stakeholder asks:

    {question}

Answer with the novalake MCP tools. Business numbers come from the governed measures of the semantic layer:
find the measure with list_metrics and compute the answer with query_metric (published data, main).

Answer with only one JSON object, no other text:
{{
  "rows": [{{"key": the value of the grouping dimension (a currency, a country, a product id, a payment method,
             a carrier), or null when the answer is a single number, "value": the number as query_metric
             returned it, not rounded}}],
  "query": the exact query_metric arguments whose result gives these rows (measures, dimensions, filters,
           time_range, order, limit),
  "summary": one sentence with the answer in business words
}}
"""

ANSWER_SCHEMA = {
    "type": "object",
    "properties": {
        "rows": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"key": {"type": ["string", "null"]}, "value": {"type": "number"}},
                "required": ["key", "value"],
            },
        },
        "query": {"type": "object"},
        "summary": {"type": "string"},
    },
    "required": ["rows", "query", "summary"],
}


def build_prompt(question: MetricQuestion) -> str:
    return PROMPT.format(question=question.question)


def mcp_client(endpoint: MCPEndpoint) -> Any:
    """An MCP client session for the endpoint: Streamable HTTP, or stdio through a command (host agents)."""
    from mcp import Client, StdioServerParameters

    if endpoint.command:
        return Client(StdioServerParameters(command=endpoint.command[0], args=list(endpoint.command[1:])))
    return Client(endpoint.url)


@dataclass
class MetricResult:
    answer: MetricAnswer
    seconds: float
    details: Dict[str, Any] = field(default_factory=dict)


class BaselineMetricAgent:
    name = "baseline"

    def __init__(self, endpoint: MCPEndpoint = MCPEndpoint()) -> None:
        self.endpoint = endpoint

    def answer(self, question: MetricQuestion) -> MetricResult:
        async def run() -> Dict[str, Any]:
            async with mcp_client(self.endpoint) as client:
                return await _call(client, "query_metric", dict(question.reference))

        start = time.monotonic()
        result = asyncio.run(run())
        if "error" in result:
            return MetricResult(MetricAnswer(query=dict(question.reference), summary=result["error"]), time.monotonic() - start)
        values = query_rows_map(result["rows"], question.reference["measures"][0])
        rows = [{"key": key or None, "value": value} for key, value in values.items()]
        answer = MetricAnswer(rows, dict(question.reference), f"{question.measure} from the reference query (baseline).")
        return MetricResult(answer, time.monotonic() - start)


class ClaudeMetricAgent:
    name = "claude"

    def __init__(self, endpoint: MCPEndpoint = MCPEndpoint(), binary: str = "", model: str = "") -> None:
        self.claude = ClaudeCodeAgent(endpoint, binary=binary, model=model)

    def answer(self, question: MetricQuestion) -> MetricResult:
        parsed, text, details, seconds = self.claude.run(build_prompt(question), ANSWER_SCHEMA)
        if parsed:
            answer = MetricAnswer.from_dict(parsed)
        else:
            answer = MetricAnswer(summary=f"No JSON answer. Claude Code said: {text[:500]}")
        return MetricResult(answer, seconds, details)


def make_metric_agent(kind: str, endpoint: MCPEndpoint, model: str = "", claude_bin: str = "") -> Any:
    if kind == "baseline":
        return BaselineMetricAgent(endpoint)
    if kind == "claude":
        return ClaudeMetricAgent(endpoint, binary=claude_bin, model=model)
    raise ValueError(f"Unknown agent {kind!r}")
