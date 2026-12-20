"""Run local coding-agent CLIs (Claude Code, Codex, Antigravity) as council members.

Each member runs headless in a working directory and returns its final answer,
optionally shaped by a JSON schema. Only read tools are granted where the CLI
supports it; callers should still point cwd at a disposable snapshot.
"""

import asyncio
import json
import os
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

KINDS = ("claude", "codex", "agy")

# Environment variables that make a child agent act on the parent's terminal
# session (Rex and herdr status hooks, session renames).
_STRIPPED_ENV_PREFIXES = ("REX_", "HERDR_")


@dataclass(frozen=True)
class AgentSpec:
    """One council member: a CLI kind and an optional model override."""

    kind: str
    model: Optional[str] = None

    @property
    def name(self) -> str:
        return f"{self.kind}:{self.model}" if self.model else self.kind

    @classmethod
    def parse(cls, text: str) -> "AgentSpec":
        kind, _, model = text.strip().partition(":")
        if kind not in KINDS:
            raise ValueError(f"unknown agent kind {kind!r}; expected one of {', '.join(KINDS)}")
        return cls(kind=kind, model=model or None)


@dataclass
class AgentResult:
    member: str
    ok: bool
    text: str = ""
    structured: Optional[Any] = None
    error: Optional[str] = None
    duration_s: float = 0.0


def build_command(
    spec: AgentSpec,
    prompt: str,
    cwd: Path,
    schema: Optional[Dict[str, Any]],
    schema_file: Optional[Path],
    last_message_file: Optional[Path],
) -> List[str]:
    """Return the argv that runs one headless, read-only turn of the agent."""
    if spec.kind == "claude":
        argv = [
            "claude", "-p", prompt,
            "--output-format", "json",
            "--permission-mode", "dontAsk",
            "--allowedTools", "Read", "Grep", "Glob",
        ]
        if schema is not None:
            argv += ["--json-schema", json.dumps(schema)]
    elif spec.kind == "codex":
        argv = [
            "codex", "exec",
            "-C", str(cwd),
            "-s", "read-only",
            "--skip-git-repo-check",
            "--color", "never",
            "-o", str(last_message_file),
        ]
        if schema_file is not None:
            argv += ["--output-schema", str(schema_file)]
        if spec.model:
            argv += ["-m", spec.model]
        argv.append(prompt)
        return argv
    elif spec.kind == "agy":
        argv = ["agy", "-p", prompt, "--sandbox", "--output-format", "json"]
        if schema is not None:
            argv += ["--json-schema", json.dumps(schema)]
    else:
        raise ValueError(f"unknown agent kind {spec.kind!r}")

    if spec.model:
        argv += ["--model", spec.model]
    return argv


def parse_output(
    spec: AgentSpec,
    stdout: str,
    last_message: Optional[str],
    want_structured: bool,
) -> AgentResult:
    """Turn one CLI's output into an AgentResult. Never raises on bad output."""
    member = spec.name
    try:
        if spec.kind == "claude":
            data = json.loads(stdout)
            if data.get("is_error") or data.get("subtype") != "success":
                return AgentResult(member, False, error=f"claude {data.get('subtype')}: {data.get('result')}")
            text = data.get("result") or ""
            structured = data.get("structured_output")
        elif spec.kind == "agy":
            data = json.loads(stdout)
            if data.get("status") != "SUCCESS":
                return AgentResult(member, False, error=f"agy status {data.get('status')}: {data.get('response')}")
            text = data.get("response") or ""
            structured = data.get("structured_output")
        elif spec.kind == "codex":
            if not last_message:
                return AgentResult(member, False, error="codex wrote no final message")
            text = last_message.strip()
            structured = json.loads(text) if want_structured else None
        else:
            raise ValueError(f"unknown agent kind {spec.kind!r}")
    except json.JSONDecodeError as exc:
        return AgentResult(member, False, error=f"{spec.kind} output is not valid JSON: {exc}")

    if want_structured and structured is None:
        return AgentResult(member, False, text=text, error=f"{spec.kind} returned no structured output")
    if want_structured:
        text = json.dumps(structured, indent=2)
    return AgentResult(member, True, text=text, structured=structured)


def child_env() -> Dict[str, str]:
    return {k: v for k, v in os.environ.items() if not k.startswith(_STRIPPED_ENV_PREFIXES)}


async def run_agent(
    spec: AgentSpec,
    prompt: str,
    cwd: Path,
    schema: Optional[Dict[str, Any]] = None,
    timeout_s: float = 900.0,
) -> AgentResult:
    """Run one agent turn. Failures come back as ok=False with the reason."""
    start = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="council-agent-") as tmp:
        tmp_path = Path(tmp)
        schema_file = None
        if schema is not None:
            schema_file = tmp_path / "schema.json"
            schema_file.write_text(json.dumps(schema))
        last_message_file = tmp_path / "last_message.txt"

        argv = build_command(spec, prompt, cwd, schema, schema_file, last_message_file)
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                cwd=str(cwd),
                env=child_env(),
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except FileNotFoundError:
            return AgentResult(spec.name, False, error=f"{argv[0]} is not on PATH")

        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout_s)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            return AgentResult(spec.name, False, error=f"timed out after {timeout_s:.0f}s",
                               duration_s=time.monotonic() - start)

        duration = time.monotonic() - start
        if proc.returncode != 0:
            tail = stderr.decode(errors="replace").strip()[-2000:]
            return AgentResult(spec.name, False, error=f"exit {proc.returncode}: {tail}", duration_s=duration)

        last_message = last_message_file.read_text() if last_message_file.exists() else None
        result = parse_output(spec, stdout.decode(errors="replace"), last_message, schema is not None)
        result.duration_s = duration
        return result
