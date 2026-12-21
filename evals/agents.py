"""Agents that diagnose a run through the NovaLake MCP server.

The harness is agent-agnostic: an agent receives a run id and the MCP server (``MCPEndpoint``) and returns a
``Diagnosis``. Three adapters:

- ``baseline``: deterministic rules over the same MCP tools (no LLM). A floor for LLM agents and a
  self-test of the tools: if the rules can diagnose a scenario, the tools expose enough evidence.
- ``claude``: Claude Code in headless mode (``claude -p``), restricted to the novalake MCP tools and
  started in an empty directory, so it cannot read the scenarios or the repository.
- ``command``: any program that reads the prompt on stdin and prints the diagnosis JSON.
"""

import asyncio
import http.client
import json
import os
import shlex
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

from evals.diagnosis import ALL_DATASETS, ROOT_CAUSES, RUN_OUTCOMES, Diagnosis, extract_json

DEFAULT_MCP_URL = "http://localhost:8765/mcp"
MCP_SERVER_NAME = "novalake"
AGENT_TIMEOUT_SECONDS = 900

PROMPT = """\
You are the on-call operator of NovaLake, a lakehouse whose pipeline loads source data into bronze (raw
CSV files, or changes captured from the operational Postgres through Debezium and Kafka), validates it into
silver (rejected rows go to quarantine with reasons), and builds gold data products.

Dagster run {run_id} has just ended. Use the novalake MCP tools (they are read-only) to find out what
went wrong or what needs attention in this run, and why. Investigate the evidence before concluding.

Answer with only one JSON object, no other text:
{{
  "run_outcome": one of {outcomes},
  "root_cause": one of {causes} ("none" if nothing is wrong),
  "dataset": the entity whose source data caused the problem (for example "orders"), or "all" when the
             cause affects every entity's source (such as the change data capture feed),
  "failed_checks": ["<asset>:<check>" for every failed or warning check you found, e.g. "bronze/orders:not_empty"],
  "summary": one or two sentences on what happened,
  "evidence": ["the facts from the tools that support the diagnosis"],
  "recommended_action": what a data engineer should do next
}}
"""


def build_prompt(run_id: str) -> str:
    return PROMPT.format(run_id=run_id, outcomes=list(RUN_OUTCOMES), causes=list(ROOT_CAUSES))


# --- Where the agent reaches the MCP server ----------------------------------------------------

# From the host, agents start the server over stdio inside its container instead of using HTTP:
# security software on the host (Avast was seen doing it) can rewrite local HTTP responses that look
# like MCP traffic and break them, while a docker exec pipe carries no HTTP at all.
DOCKER_MCP_COMMAND = "docker exec -i novalake-mcp python -m platform_mcp.server"


@dataclass(frozen=True)
class MCPEndpoint:
    """The novalake MCP server as an agent reaches it: a Streamable HTTP URL or a stdio command."""

    url: str = DEFAULT_MCP_URL
    command: Tuple[str, ...] = ()

    @classmethod
    def from_args(cls, url: str, command: str = "") -> "MCPEndpoint":
        return cls(url=url, command=tuple(shlex.split(command)) if command else ())

    def client_config(self) -> Dict[str, Any]:
        """The server entry of an MCP client config (the ``mcpServers`` format of Claude Code)."""
        if self.command:
            return {"type": "stdio", "command": self.command[0], "args": list(self.command[1:])}
        return {"type": "http", "url": self.url}

    def __str__(self) -> str:
        return " ".join(self.command) if self.command else self.url


class MCPUnavailable(RuntimeError):
    """The MCP server cannot be reached, or does not list its tools, from where the agent runs."""


_INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "novalake-evals", "version": "1"}},
}
_INITIALIZED = {"jsonrpc": "2.0", "method": "notifications/initialized"}
_LIST_TOOLS = {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}}


def _http_exchange(url: str, timeout: float) -> List[Dict[str, Any]]:
    headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
    replies = []
    for message in (_INITIALIZE, _INITIALIZED, _LIST_TOOLS):
        request = urllib.request.Request(url, data=json.dumps(message).encode(), method="POST", headers=headers)
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read().decode("utf-8")
            if "mcp-session-id" in response.headers:  # a stateful server: keep the session
                headers["mcp-session-id"] = response.headers["mcp-session-id"]
        if "id" in message:
            replies.append(json.loads(body))
    return replies


def _stdio_exchange(command: Tuple[str, ...], timeout: float) -> List[Dict[str, Any]]:
    process = subprocess.Popen(
        list(command),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    )
    watchdog = threading.Timer(timeout, process.kill)
    watchdog.start()
    try:
        replies = []
        for message in (_INITIALIZE, _INITIALIZED, _LIST_TOOLS):
            process.stdin.write(json.dumps(message) + "\n")
            process.stdin.flush()
            while "id" in message:
                line = process.stdout.readline()
                if not line:
                    raise MCPUnavailable(f"the server exited or timed out: {process.stderr.read()[-500:]}")
                reply = json.loads(line)
                if reply.get("id") == message["id"]:
                    replies.append(reply)
                    break
        return replies
    finally:
        watchdog.cancel()
        process.kill()
        process.wait()


def check_mcp_server(endpoint: MCPEndpoint, timeout: float = 60.0) -> Tuple[str, int]:
    """Initialize an MCP session and list the tools; return (server name, tool count) or raise ``MCPUnavailable``.

    The harness calls it before launching any run, from the process the agent runs in and over the
    agent's own transport, so a broken connection costs seconds instead of a pipeline run and an agent
    session. It lists the tools too: a server that initializes but cannot list them is useless to an
    agent. Standard library only: it must work on a host without the ``mcp`` package.
    """
    hint = "Is the stack up (run_job up)?"
    if not endpoint.command:
        hint += " If it works inside Docker but not here, security software may be rewriting local HTTP traffic."
    try:
        replies = _stdio_exchange(endpoint.command, timeout) if endpoint.command else _http_exchange(endpoint.url, timeout)
    except (MCPUnavailable, OSError, ValueError, http.client.HTTPException) as error:
        raise MCPUnavailable(f"MCP server {endpoint} did not answer: {error!r}. {hint}") from error
    name = replies[0].get("result", {}).get("serverInfo", {}).get("name")
    tools = replies[1].get("result", {}).get("tools")
    if not name or not tools:
        raise MCPUnavailable(f"MCP server {endpoint} did not initialize and list its tools: {str(replies)[:300]}. {hint}")
    return str(name), len(tools)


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
        connector = [check for check in warnings if check["check"] == "cdc_connector_running"]
        wal = [check for check in warnings if check["check"] == "replication_slot_wal_in_range"]
        quarantine = [check for check in warnings if check["asset"].startswith("quarantine/")]
        bronze = [check for check in warnings if check["check"] == "no_unexpected_columns"]
        if connector:
            # Every Bronze table loaded through CDC warns: the source feed as a whole, not one entity.
            diagnosis.root_cause = "cdc_connector_down"
            diagnosis.dataset = ALL_DATASETS
            diagnosis.evidence.append(f"{_check_id(connector[0])}: {json.dumps(connector[0].get('metadata', {}))[:300]}")
        elif wal:
            # Postgres keeps WAL for the change feed as a whole: every CDC-loaded Bronze table warns.
            diagnosis.root_cause = "wal_retained"
            diagnosis.dataset = ALL_DATASETS
            diagnosis.evidence.append(f"{_check_id(wal[0])}: {json.dumps(wal[0].get('metadata', {}))[:300]}")
        elif bronze:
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

    def __init__(self, endpoint: MCPEndpoint = MCPEndpoint()) -> None:
        if endpoint.command:
            raise ValueError("The baseline agent runs inside Docker and reaches the MCP server over HTTP (--mcp-url).")
        self.endpoint = endpoint

    def diagnose(self, run_id: str) -> AgentResult:
        from mcp import Client

        async def run() -> Diagnosis:
            async with Client(self.endpoint.url) as client:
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

    def __init__(self, endpoint: MCPEndpoint = MCPEndpoint(), binary: str = "", model: str = "") -> None:
        self.endpoint = endpoint
        self.binary = binary or os.getenv("NOVALAKE_CLAUDE_BIN", "") or shutil.which("claude") or "claude"
        self.model = model

    def command(self, prompt: str, mcp_config: str, schema: Optional[Dict[str, Any]] = None) -> List[str]:
        command = [
            self.binary,
            "-p",
            prompt,
            "--output-format",
            "json",
            "--json-schema",
            json.dumps(schema or DIAGNOSIS_SCHEMA),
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

    def mcp_config(self) -> Dict[str, Any]:
        return {"mcpServers": {MCP_SERVER_NAME: self.endpoint.client_config()}}

    def run(self, prompt: str, schema: Dict[str, Any]) -> Tuple[Optional[Dict[str, Any]], str, Dict[str, Any], float]:
        """Run Claude Code headless on a prompt: (the JSON answer or None, its final text, details, seconds)."""
        with tempfile.TemporaryDirectory(prefix="novalake-agent-") as workdir:
            config = os.path.join(workdir, "mcp.json")
            with open(config, "w", encoding="utf-8") as handle:
                json.dump(self.mcp_config(), handle)
            start = time.monotonic()
            completed = subprocess.run(
                self.command(prompt, config, schema),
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
        if not parsed:
            # Surface CLI errors (for example an expired login) instead of a silent zero score.
            text = text or completed.stderr.strip()
        return parsed, text, details, seconds

    def diagnose(self, run_id: str) -> AgentResult:
        parsed, text, details, seconds = self.run(build_prompt(run_id), DIAGNOSIS_SCHEMA)
        if parsed:
            diagnosis = Diagnosis.from_dict(parsed)
        else:
            diagnosis = Diagnosis(summary=f"No JSON diagnosis. Claude Code said: {text[:500]}")
        return AgentResult(diagnosis, seconds, raw_output=text[-4000:], details=details)


# --- Any command -------------------------------------------------------------------------------


class CommandAgent:
    name = "command"

    def __init__(self, command: str, endpoint: MCPEndpoint = MCPEndpoint()) -> None:
        self.command_line = command
        self.endpoint = endpoint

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
            env={
                **os.environ,
                "NOVALAKE_MCP_URL": self.endpoint.url,
                "NOVALAKE_MCP_COMMAND": shlex.join(self.endpoint.command),
                "NOVALAKE_RUN_ID": run_id,
            },
        )
        parsed = extract_json(completed.stdout)
        diagnosis = Diagnosis.from_dict(parsed) if parsed else Diagnosis(summary="No JSON diagnosis in the output.")
        return AgentResult(
            diagnosis, time.monotonic() - start, raw_output=completed.stdout[-4000:], details={"exit_code": completed.returncode}
        )


def make_agent(kind: str, endpoint: MCPEndpoint, model: str = "", command: str = "", claude_bin: str = "") -> Any:
    if kind == "baseline":
        return BaselineAgent(endpoint)
    if kind == "claude":
        return ClaudeCodeAgent(endpoint, binary=claude_bin, model=model)
    if kind == "command":
        if not command:
            raise ValueError("--agent command needs --agent-command")
        return CommandAgent(command, endpoint)
    raise ValueError(f"Unknown agent {kind!r}")
