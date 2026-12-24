"""Run local coding-agent CLIs (Claude Code, Codex, Antigravity) as council members.

Each member runs headless in a working directory and returns its final answer,
optionally shaped by a JSON schema. Only read tools are granted where the CLI
supports it; callers should still point cwd at a disposable snapshot.
"""

import asyncio
import json
import os
import shutil
import signal
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

KINDS = ("claude", "codex", "agy")

# Environment variables that make a child agent act on the parent's terminal
# session (Rex and herdr status hooks, session renames).
_STRIPPED_ENV_PREFIXES = ("REX_", "HERDR_")

# agy has no stdin prompt in text mode, and a prompt carrying a diff and every
# answer can exceed the OS argument limit, so agy reads its prompt from a file.
AGY_PROMPT_FILE = ".council-prompt.md"
AGY_POINTER = (
    f"Read the file {AGY_PROMPT_FILE} in the working directory. It holds your full "
    "instructions. Follow them and reply with the answer they ask for. Shell "
    "commands, file edits, web access and subagents are disabled for this task, so "
    "use only your file-reading tools on files in the working directory."
)
# Session-only settings that make agy read-only. Unset, agentMode defaults to
# "auto", which edits workspace files, creates files and reads any file outside
# the workspace without asking. In the default mode ("") with request-review,
# headless agy soft-denies every action that would need approval, which covers
# reads outside the workspace. The deny rules block what is left: file writes,
# shell commands (a shell can write and read anywhere the sandbox allows, such
# as the temp dir), MCP tools and web access. Deny beats allow, so the home
# rule also overrides read grants saved in the user's agy settings. Snapshots
# live in the system temp dir, outside home.
AGY_SETTINGS = {
    "agentMode": "",
    "toolPermission": "request-review",
    "allowNonWorkspaceAccess": False,
    "permissions": {
        "deny": [
            f"read_file({Path.home()})",
            "write_file(*)",
            "command(*)",
            "mcp(*)",
            "read_url(*)",
            "execute_url(*)",
        ],
    },
}


# Folders that agy loads hooks, plugins and MCP servers from. Those run commands
# outside its permission rules, and agy documents no setting that turns them off.
AGY_CONFIG_DIRS = (".agents", "_agents", ".agent", "_agent")


def remove_agy_config(cwd: Path) -> List[str]:
    """Delete the repo's own agy configuration from a disposable copy.

    Returns the names removed. Each name is opened, not compared with a
    listing, because macOS also opens ".Agents" and ".agent\u017f" as ".agents".
    """
    removed = []
    for name in AGY_CONFIG_DIRS:
        path = cwd / name
        if not os.path.lexists(path):
            continue
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        else:
            path.unlink()
        removed.append(name)
    return removed


CODEX_PROFILE = "llm-council"


def codex_read_only_config() -> List[str]:
    """Return codex -c overrides for a profile that reads only the workspace.

    The read-only sandbox still reads any file on the machine. This permission
    profile grants reads to the workspace (the -C directory), the platform paths
    common tools need, and codex's own bin directories, which its sandbox helper
    starts from; it denies everything else. :minimal also opens the temp dirs
    for reading and writing, so they are denied; the workspace, a snapshot
    inside the temp dir, stays readable because its grant is more specific.
    Network access and web search are off too.
    """
    grants = {":minimal": "read"}
    for temp in {os.path.realpath("/tmp"), os.path.realpath(tempfile.gettempdir())}:
        grants[temp] = "deny"
    binary = shutil.which("codex")
    if binary:
        grants[os.path.dirname(binary)] = "read"
        grants[os.path.dirname(os.path.realpath(binary))] = "read"
    entries = [f"{json.dumps(path)}={json.dumps(mode)}" for path, mode in grants.items()]
    entries.append('":workspace_roots"={"."="read"}')
    return [
        "-c", 'web_search="disabled"',
        "-c", f'default_permissions="{CODEX_PROFILE}"',
        "-c", f"permissions.{CODEX_PROFILE}.filesystem={{{', '.join(entries)}}}",
        "-c", f"permissions.{CODEX_PROFILE}.network.enabled=false",
    ]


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
    cwd: Path,
    schema: Optional[Dict[str, Any]],
    schema_file: Optional[Path],
    last_message_file: Optional[Path],
) -> List[str]:
    """Return the argv that runs one headless turn of the agent.

    claude and codex read the prompt from stdin; agy reads AGY_PROMPT_FILE.
    """
    if spec.kind == "claude":
        argv = [
            "claude", "-p",
            "--output-format", "json",
            "--permission-mode", "dontAsk",
            # --tools limits which built-in tools exist at all, so allow rules
            # in the user's own settings cannot add Bash, Edit or Write.
            "--tools", "Read,Grep,Glob",
            # No allow rules: these tools then read the working directory
            # freely, and dontAsk refuses reads anywhere else. The deny rule
            # covers home even so.
            "--disallowedTools", "Read(~/**)",
            "--strict-mcp-config",
            # Load no user or project settings. The repo's settings can run
            # shell commands through hooks and through apiKeyHelper, which
            # disableAllHooks does not stop. Members read CLAUDE.md as a file.
            "--setting-sources", "",
        ]
        if schema is not None:
            argv += ["--json-schema", json.dumps(schema)]
    elif spec.kind == "codex":
        argv = [
            "codex", "exec",
            "-C", str(cwd),
            *codex_read_only_config(),
            "--skip-git-repo-check",
            "--color", "never",
            "-o", str(last_message_file),
        ]
        if schema_file is not None:
            argv += ["--output-schema", str(schema_file)]
        if spec.model:
            argv += ["-m", spec.model]
        argv.append("-")
        return argv
    elif spec.kind == "agy":
        argv = [
            "agy", "-p", AGY_POINTER,
            "--sandbox",
            "--settings", json.dumps(AGY_SETTINGS),
            "--output-format", "json",
        ]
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
            # A denied tool call ends the turn early but still reports SUCCESS,
            # with an empty or partial response.
            denied = data.get("denied_actions")
            if denied:
                actions = ", ".join(sorted({d.get("action", "?") for d in denied}))
                return AgentResult(member, False, error=f"agy stopped after a denied {actions} call")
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
    """Run one agent turn. Failures come back as ok=False with the reason.

    cwd must be a disposable copy owned by this call alone, because the agy
    member deletes files there and reads its prompt file from there.
    """
    start = time.monotonic()
    with tempfile.TemporaryDirectory(prefix="council-agent-") as tmp:
        tmp_path = Path(tmp)
        schema_file = None
        if schema is not None:
            schema_file = tmp_path / "schema.json"
            schema_file.write_text(json.dumps(schema))
        last_message_file = tmp_path / "last_message.txt"

        argv = build_command(spec, cwd, schema, schema_file, last_message_file)
        stdin_data = prompt.encode()
        if spec.kind == "agy":
            removed = remove_agy_config(cwd)
            if removed:
                prompt += (
                    f"\n\nNote: {', '.join(removed)} at the repository root exist in the commit but were "
                    "left out of your copy. Do not report them or their files as missing."
                )
            (cwd / AGY_PROMPT_FILE).write_text(prompt)
            stdin_data = b""
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                cwd=str(cwd),
                env=child_env(),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                # Own process group, so a timeout or Ctrl-C also stops the
                # agent's children (sandbox shells, MCP servers, subagents).
                start_new_session=True,
            )
        except FileNotFoundError:
            return AgentResult(spec.name, False, error=f"{argv[0]} is not on PATH")
        except OSError as exc:
            return AgentResult(spec.name, False, error=f"could not start {argv[0]}: {exc}")

        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(stdin_data), timeout=timeout_s)
        except asyncio.TimeoutError:
            await _kill_group(proc)
            return AgentResult(spec.name, False, error=f"timed out after {timeout_s:.0f}s",
                               duration_s=time.monotonic() - start)
        except asyncio.CancelledError:
            await _kill_group(proc)
            raise

        duration = time.monotonic() - start
        if proc.returncode != 0:
            tail = stderr.decode(errors="replace").strip()[-2000:]
            return AgentResult(spec.name, False, error=f"exit {proc.returncode}: {tail}", duration_s=duration)

        last_message = last_message_file.read_text() if last_message_file.exists() else None
        result = parse_output(spec, stdout.decode(errors="replace"), last_message, schema is not None)
        result.duration_s = duration
        return result


async def _kill_group(proc: asyncio.subprocess.Process) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    await proc.wait()
