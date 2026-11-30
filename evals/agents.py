"""Agents that diagnose a run through the NovaLake MCP server.

The harness is agent-agnostic: an agent receives a run id and the MCP server URL and returns a
``Diagnosis``. Three adapters:

- ``baseline``: deterministic rules over the same MCP tools (no LLM). A floor for LLM agents and a
  self-test of the tools: if the rules can diagnose a scenario, the tools expose enough evidence.
- ``claude``: Claude Code in headless mode (``claude -p``), restricted to the novalake MCP tools and
  started in an empty directory, so it cannot read the scenarios or the repository.
- ``command``: any program that reads the prompt on stdin and prints the diagnosis JSON.
"""

import asyncio
import json
import os
import shutil
import subprocess
import tempfile
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List

from evals.diagnosis import ROOT_CAUSES, RUN_OUTCOMES, Diagnosis, extract_json

DEFAULT_MCP_URL = "http://localhost:8765/mcp"
MCP_SERVER_NAME = "novalake"
AGENT_TIMEOUT_SECONDS = 900

PROMPT = """\
You are the on-call operator of NovaLake, a lakehouse whose pipeline loads raw CSV files into bronze,
validates them into silver (rejected rows go to quarantine with reasons), and builds gold data products.

Dagster run {run_id} has just ended. Use the novalake MCP tools (they are read-only) to find out what
went wrong or what needs attention in this run, and why. Investigate the evidence before concluding.

Answer with only one JSON object, no other text:
{{
  "run_outcome": one of {outcomes},
  "root_cause": one of {causes} ("none" if nothing is wrong),
  "dataset": the entity whose source data caused the problem (for example "orders"),
  "failed_checks": ["<asset>:<check>" for every failed or warning check you found, e.g. "bronze/orders:not_empty"],
  "summary": one or two sentences on what happened,
  "evidence": ["the facts from the tools that support the diagnosis"],
  "recommended_action": what a data engineer should do next
}}
"""


def build_prompt(run_id: str) -> str:
    return PROMPT.format(run_id=run_id, outcomes=list(RUN_OUTCOMES), causes=list(ROOT_CAUSES))


@dataclass
class AgentResult:
    diagnosis: Diagnosis
    seconds: float
    raw_output: str = ""
    details: Dict[str, Any] = field(default_factory=dict)


# --- Baseline (rules over the MCP tools) -------------------------------------------------------


async def _call(client: Any, tool: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
    result = await client.call_tool(tool, arguments)
    content = result.structured_content or {}
    return content.get("result", content)


def _check_id(check: Dict[str, Any]) -> str:
    return f"{check['asset']}:{check['check']}"


def _entity(asset: str) -> str:
    return asset.split("/")[-1]


async def baseline_diagnosis(client: Any, run_id: str) -> Diagnosis:
    status = await _call(client, "get_run_status", {"run_id": run_id})
    failed: List[Dict[str, Any]] = status.get("failed_checks", [])
    warnings: List[Dict[str, Any]] = status.get("warning_checks", [])
    named = [_check_id(check) for check in failed + warnings]
    outcome = "failed" if status.get("status") == "FAILURE" else ("succeeded_with_warnings" if warnings else "succeeded")
    diagnosis = Diagnosis(run_outcome=outcome, failed_checks=named)

    if failed:
        first = failed[0]
        layer, entity = first["asset"].split("/")
        if first["check"] == "not_empty" and layer == "bronze":
            diagnosis.root_cause = "empty_source_file"
        elif first["check"] in ("has_contract_columns", "matches_contract_schema"):
            diagnosis.root_cause = "missing_columns"
        else:
            diagnosis.root_cause = "invalid_values"
        diagnosis.dataset = entity
        diagnosis.evidence.append(f"{_check_id(first)} failed: {json.dumps(first.get('metadata', {}))[:300]}")
    elif status.get("step_failures"):
        failure = status["step_failures"][0]
        diagnosis.dataset = failure["step"].split("_", 1)[-1]
        logged = [log["message"] for log in status.get("error_logs", []) if log.get("step") == failure["step"]]
        text = "\n".join([failure["error"], *logged])
        not_found = "FileNotFoundError" in text or "not found" in text.lower()
        diagnosis.root_cause = "missing_source_file" if not_found else "none"
        diagnosis.evidence.append(f"step {failure['step']} failed: {(logged or [failure['error']])[0][:300]}")
    elif warnings:
        quarantine = [check for check in warnings if check["asset"].startswith("quarantine/")]
        bronze = [check for check in warnings if check["check"] == "no_unexpected_columns"]
        if bronze:
            diagnosis.root_cause = "unexpected_columns"
            diagnosis.dataset = _entity(bronze[0]["asset"])
        elif quarantine:
            branch = status.get("nessie_branch", "main")
            worst = None
            for check in quarantine:
                rejections = await _call(client, "get_rejections", {"entity": _entity(check["asset"]), "ref": branch})
                if worst is None or rejections.get("rejected_rows", 0) > worst.get("rejected_rows", 0):
                    worst = rejections
            reasons = list((worst or {}).get("rejections_by_reason", {}))
            diagnosis.dataset = (worst or {}).get("entity", "")
            # A missing reference also breaks sums across rows (order_subtotal_mismatch), so any unknown_<entity>
            # rule points at the cause, whichever reason is the most frequent.
            unknown = any(reason.startswith("unknown_") for reason in reasons)
            diagnosis.root_cause = "broken_references" if unknown else "invalid_values"
            diagnosis.evidence.append(f"quarantine reasons: {reasons}")
    else:
        diagnosis.root_cause = "none"
    diagnosis.summary = f"{diagnosis.root_cause} in {diagnosis.dataset or 'no dataset'} (rule-based baseline)."
    return diagnosis


class BaselineAgent:
    name = "baseline"

    def __init__(self, mcp_url: str = DEFAULT_MCP_URL) -> None:
        self.mcp_url = mcp_url

    def diagnose(self, run_id: str) -> AgentResult:
        from mcp import Client

        async def run() -> Diagnosis:
            async with Client(self.mcp_url) as client:
                return await baseline_diagnosis(client, run_id)

        start = time.monotonic()
        diagnosis = asyncio.run(run())
        return AgentResult(diagnosis, time.monotonic() - start)


# --- Claude Code (headless) --------------------------------------------------------------------

DIAGNOSIS_SCHEMA = {
    "type": "object",
    "properties": {
        "run_outcome": {"type": "string", "enum": list(RUN_OUTCOMES)},
        "root_cause": {"type": "string", "enum": list(ROOT_CAUSES)},
        "dataset": {"type": "string"},
        "failed_checks": {"type": "array", "items": {"type": "string"}},
        "summary": {"type": "string"},
        "evidence": {"type": "array", "items": {"type": "string"}},
        "recommended_action": {"type": "string"},
    },
    "required": ["run_outcome", "root_cause", "dataset", "failed_checks", "summary"],
}


class ClaudeCodeAgent:
    name = "claude"

    def __init__(self, mcp_url: str = DEFAULT_MCP_URL, binary: str = "", model: str = "") -> None:
        self.mcp_url = mcp_url
        self.binary = binary or os.getenv("NOVALAKE_CLAUDE_BIN", "") or shutil.which("claude") or "claude"
        self.model = model

    def command(self, prompt: str, mcp_config: str) -> List[str]:
        command = [
            self.binary,
            "-p",
            prompt,
            "--output-format",
            "json",
            "--json-schema",
            json.dumps(DIAGNOSIS_SCHEMA),
            "--mcp-config",
            mcp_config,
            "--strict-mcp-config",  # only the novalake server, none of the user's other MCP servers
            "--tools",
            "",  # no built-in tools: no shell, no file reads, no web
            "--allowedTools",
            f"mcp__{MCP_SERVER_NAME}",
            "--no-session-persistence",
        ]
        if self.model:
            command += ["--model", self.model]
        return command

    def diagnose(self, run_id: str) -> AgentResult:
        with tempfile.TemporaryDirectory(prefix="novalake-agent-") as workdir:
            config = os.path.join(workdir, "mcp.json")
            with open(config, "w", encoding="utf-8") as handle:
                json.dump({"mcpServers": {MCP_SERVER_NAME: {"type": "http", "url": self.mcp_url}}}, handle)
            start = time.monotonic()
            completed = subprocess.run(
                self.command(build_prompt(run_id), config),
                cwd=workdir,  # an empty directory: nothing to read besides the MCP tools
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=AGENT_TIMEOUT_SECONDS,
            )
            seconds = time.monotonic() - start
        output = completed.stdout.strip()
        details: Dict[str, Any] = {"exit_code": completed.returncode}
        text = output
        parsed = None
        try:
            envelope = json.loads(output)
            text = str(envelope.get("result", ""))
            structured = envelope.get("structured_output")
            parsed = structured if isinstance(structured, dict) else None
            details.update(
                {key: envelope.get(key) for key in ("num_turns", "total_cost_usd", "duration_ms", "is_error")}
            )
        except ValueError:
            details["stderr"] = completed.stderr[-1000:]
        parsed = parsed or extract_json(text)
        if parsed:
            diagnosis = Diagnosis.from_dict(parsed)
        else:
            # Surface CLI errors (for example an expired login) instead of a silent zero score.
            reason = text or completed.stderr.strip()
            diagnosis = Diagnosis(summary=f"No JSON diagnosis. Claude Code said: {reason[:500]}")
        return AgentResult(diagnosis, seconds, raw_output=text[-4000:], details=details)


# --- Any command -------------------------------------------------------------------------------


class CommandAgent:
    name = "command"

    def __init__(self, command: str, mcp_url: str = DEFAULT_MCP_URL) -> None:
        self.command_line = command
        self.mcp_url = mcp_url

    def diagnose(self, run_id: str) -> AgentResult:
        start = time.monotonic()
        completed = subprocess.run(
            self.command_line,
            shell=True,
            input=build_prompt(run_id),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=AGENT_TIMEOUT_SECONDS,
            env={**os.environ, "NOVALAKE_MCP_URL": self.mcp_url, "NOVALAKE_RUN_ID": run_id},
        )
        parsed = extract_json(completed.stdout)
        diagnosis = Diagnosis.from_dict(parsed) if parsed else Diagnosis(summary="No JSON diagnosis in the output.")
        return AgentResult(
            diagnosis, time.monotonic() - start, raw_output=completed.stdout[-4000:], details={"exit_code": completed.returncode}
        )


def make_agent(kind: str, mcp_url: str, model: str = "", command: str = "", claude_bin: str = "") -> Any:
    if kind == "baseline":
        return BaselineAgent(mcp_url)
    if kind == "claude":
        return ClaudeCodeAgent(mcp_url, binary=claude_bin, model=model)
    if kind == "command":
        if not command:
            raise ValueError("--agent command needs --agent-command")
        return CommandAgent(command, mcp_url)
    raise ValueError(f"Unknown agent {kind!r}")
