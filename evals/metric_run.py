"""Business question evaluation harness (Module 10, ADR-022).

For each question of ``evals/metric_questions.yaml``:

1. compute the expected answer from the Gold data products on ``main`` (the question's SELECT, through the
   read-only ``query`` tool);
2. ask the agent, which answers with rows and the ``query_metric`` arguments behind them;
3. re-run those arguments with ``query_metric`` and score the answer (``evals.metrics.score``): right numbers,
   and from the question's governed measure.

No pipeline runs: the questions read what is published. The harness talks to the services only through the
MCP server, so it runs inside a NovaLake container (baseline, over HTTP) or on the host (Claude Code, over
stdio in the ``mcp`` container)::

    .\\scripts\\run_evals.ps1 -Suite metrics -Agent baseline
    .\\scripts\\run_evals.ps1 -Suite metrics -Agent claude -Scenarios revenue_2025_by_currency

Reports go to ``evals/reports/<timestamp>-metrics-<agent>.json`` and ``.md``.
"""

import argparse
import asyncio
import json
import os
import sys
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from core.semantic import load_views, measure_aliases
from evals.agents import DEFAULT_MCP_URL, MCPEndpoint, MCPUnavailable, _call, check_mcp_server
from evals.metric_agents import make_metric_agent, mcp_client
from evals.metrics import MetricQuestion, load_questions, query_arguments, score
from evals.run import REPORT_DIR

GOLD_ROW_LIMIT = 500


async def gold_answer(client: Any, question: MetricQuestion) -> List[Dict[str, Any]]:
    result = await _call(client, "query", {"sql": question.gold, "ref": "main", "limit": GOLD_ROW_LIMIT})
    if "error" in result:
        raise RuntimeError(f"question {question.id}: the Gold query failed: {result['error']}")
    if result.get("truncated"):
        raise RuntimeError(f"question {question.id}: the Gold answer has more than {GOLD_ROW_LIMIT} rows")
    return [dict(zip(result["columns"], row)) for row in result["rows"]]


def accepted_measures(question: MetricQuestion) -> List[str]:
    cube, measure = question.measure.split(".")
    return measure_aliases(load_views(), cube, measure)


def evaluate(question: MetricQuestion, agent: Any, endpoint: MCPEndpoint) -> Dict[str, Any]:
    async def gold() -> List[Dict[str, Any]]:
        async with mcp_client(endpoint) as client:
            return await gold_answer(client, question)

    expected = asyncio.run(gold())
    print(f"[{question.id}] Gold answer has {len(expected)} rows; asking {agent.name}", flush=True)
    result = agent.answer(question)

    arguments = query_arguments(result.answer.query)
    rerun: Optional[Dict[str, Any]] = None
    if arguments.get("measures"):
        async def again() -> Dict[str, Any]:
            async with mcp_client(endpoint) as client:
                return await _call(client, "query_metric", arguments)

        rerun = asyncio.run(again())
    outcome = score(question, expected, result.answer, accepted_measures(question), rerun)
    print(f"[{question.id}] score {outcome.total:.2f} {outcome.parts}", flush=True)
    for problem in outcome.problems[:5]:
        print(f"[{question.id}]   {problem}", flush=True)
    return {
        "question": question.id,
        "text": question.question,
        "measure": question.measure,
        "expected": expected,
        "answer": result.answer.to_dict(),
        "agent_seconds": round(result.seconds, 1),
        "score": outcome.total,
        "score_parts": outcome.parts,
        "problems": list(outcome.problems),
        "passed": outcome.passed,
        "agent_details": result.details,
    }


def markdown_report(agent: str, results: List[Dict[str, Any]]) -> str:
    mean = sum(r["score"] for r in results) / len(results) if results else 0.0
    lines = [
        f"# NovaLake business question evaluation: {agent}",
        "",
        f"{sum(r['passed'] for r in results)}/{len(results)} questions passed, mean score {mean:.2f}.",
        "",
        "| Question | Measure | Measure used | Answer | Governed | Score |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for r in results:
        used = ", ".join(r["answer"]["query"].get("measures") or []) or "-"
        lines.append(
            f"| {r['question']} | {r['measure']} | {used} | {r['score_parts']['answer']:.0f} "
            f"| {r['score_parts']['governed']:.0f} | {r['score']:.2f} |"
        )
    return "\n".join(lines) + "\n"


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Run NovaLake business question evaluations against an agent.")
    parser.add_argument("--agent", choices=("baseline", "claude"), default="baseline")
    parser.add_argument("--questions", default="all", help="Comma-separated question ids, or all.")
    parser.add_argument("--mcp-url", default=os.getenv("NOVALAKE_MCP_URL", DEFAULT_MCP_URL))
    parser.add_argument(
        "--mcp-command",
        default=os.getenv("NOVALAKE_MCP_COMMAND", ""),
        help="Start the MCP server over stdio with this command instead of using --mcp-url (host agents).",
    )
    parser.add_argument("--model", default="", help="Model for --agent claude.")
    parser.add_argument("--claude-bin", default="", help="Claude Code executable (default: NOVALAKE_CLAUDE_BIN or claude).")
    args = parser.parse_args(argv)

    questions = load_questions()
    if args.questions != "all":
        wanted = set(args.questions.split(","))
        unknown = wanted - {q.id for q in questions}
        if unknown:
            parser.error(f"Unknown questions: {', '.join(sorted(unknown))}")
        questions = [q for q in questions if q.id in wanted]

    endpoint = MCPEndpoint.from_args(args.mcp_url, args.mcp_command)
    try:
        server, tool_count = check_mcp_server(endpoint)
    except MCPUnavailable as error:
        print(f"Not asking any question: {error}", file=sys.stderr)
        return 2
    print(f"MCP server {server!r} lists {tool_count} tools via {endpoint}", flush=True)
    agent = make_metric_agent(args.agent, endpoint, args.model, args.claude_bin)
    results = [evaluate(question, agent, endpoint) for question in questions]

    REPORT_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    name = f"{stamp}-metrics-{args.agent}{'-' + args.model if args.model else ''}"
    (REPORT_DIR / f"{name}.json").write_text(
        json.dumps({"suite": "metrics", "agent": args.agent, "model": args.model, "results": results}, indent=2, default=str),
        encoding="utf-8",
    )
    report = markdown_report(args.agent + (f" ({args.model})" if args.model else ""), results)
    (REPORT_DIR / f"{name}.md").write_text(report, encoding="utf-8")
    print(report)
    return 0 if all(r["passed"] for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
