import asyncio
import json
import os
import stat
import tempfile
import time
from pathlib import Path

import pytest

from backend.agents import (AGY_POINTER, AGY_PROMPT_FILE, AgentSpec, build_command, parse_output,
                            remove_agy_config, run_agent)

FIXTURES = Path(__file__).parent / "fixtures"
SCHEMA = {"type": "object", "properties": {"answer": {"type": "string"}}, "required": ["answer"],
          "additionalProperties": False}


def test_spec_parse_kind_and_model():
    assert AgentSpec.parse("codex") == AgentSpec("codex", None)
    assert AgentSpec.parse(" claude:sonnet ") == AgentSpec("claude", "sonnet")
    assert AgentSpec.parse("claude:sonnet").name == "claude:sonnet"
    with pytest.raises(ValueError):
        AgentSpec.parse("gemini")


def test_claude_command_grants_only_read_tools(tmp_path):
    argv = build_command(AgentSpec("claude", "sonnet"), tmp_path, SCHEMA, None, None)
    assert argv[:2] == ["claude", "-p"]
    assert argv[argv.index("--permission-mode") + 1] == "dontAsk"
    assert argv[argv.index("--tools") + 1] == "Read,Grep,Glob"
    assert "--strict-mcp-config" in argv
    # Project settings would run the repo's own hooks and apiKeyHelper commands.
    assert argv[argv.index("--setting-sources") + 1] == ""
    # A bare "Read" allow rule would let dontAsk read any file on the machine.
    assert "--allowedTools" not in argv
    assert argv[argv.index("--disallowedTools") + 1] == "Read(~/**)"
    assert json.loads(argv[argv.index("--json-schema") + 1]) == SCHEMA
    assert argv[-2:] == ["--model", "sonnet"]


def test_codex_command_is_read_only_and_prompt_last(tmp_path):
    argv = build_command(AgentSpec("codex", "gpt-5"), tmp_path, SCHEMA,
                         tmp_path / "s.json", tmp_path / "last.txt")
    assert argv[:2] == ["codex", "exec"]
    # The read-only sandbox reads the whole disk, so a permission profile
    # replaces it. Key names come from the codex permissions docs.
    assert "-s" not in argv
    overrides = [argv[i + 1] for i, a in enumerate(argv) if a == "-c"]
    assert 'web_search="disabled"' in overrides
    assert 'default_permissions="llm-council"' in overrides
    assert "permissions.llm-council.network.enabled=false" in overrides
    profile = next(o for o in overrides if o.startswith("permissions.llm-council.filesystem="))
    assert '":minimal"="read"' in profile
    assert '":workspace_roots"={"."="read"}' in profile
    assert '"write"' not in profile
    # Measured: :minimal alone let codex read and write /private/tmp.
    assert f'{json.dumps(os.path.realpath("/tmp"))}="deny"' in profile
    assert f'{json.dumps(os.path.realpath(tempfile.gettempdir()))}="deny"' in profile
    assert argv[argv.index("-C") + 1] == str(tmp_path)
    assert argv[argv.index("--output-schema") + 1] == str(tmp_path / "s.json")
    assert argv[argv.index("-o") + 1] == str(tmp_path / "last.txt")
    assert argv[argv.index("-m") + 1] == "gpt-5"
    assert argv[-1] == "-"  # prompt from stdin


def test_agy_command_points_at_prompt_file(tmp_path):
    argv = build_command(AgentSpec("agy"), tmp_path, None, None, None)
    assert argv[:3] == ["agy", "-p", AGY_POINTER]
    assert "--sandbox" in argv
    assert argv[argv.index("--output-format") + 1] == "json"


def test_agy_command_is_read_only(tmp_path):
    # Expected values come from agy's permissions docs: agentMode "" is the
    # default mode, and these deny rules block writes, shell, MCP and web.
    argv = build_command(AgentSpec("agy"), tmp_path, None, None, None)
    settings = json.loads(argv[argv.index("--settings") + 1])
    assert settings["agentMode"] == ""
    assert settings["toolPermission"] == "request-review"
    assert settings["allowNonWorkspaceAccess"] is False
    assert set(settings["permissions"]["deny"]) >= {
        f"read_file({Path.home()})",
        "write_file(*)", "command(*)", "mcp(*)", "read_url(*)", "execute_url(*)"}
    assert "read_file(*)" not in settings["permissions"]["deny"]


def test_parse_fails_agy_turn_ended_by_denied_tool():
    # Real agy output after a read outside the workspace was soft-denied.
    stdout = (FIXTURES / "agy_denied.json").read_text()
    result = parse_output(AgentSpec("agy"), stdout, None, want_structured=False)
    assert not result.ok
    assert "denied read_file" in result.error


# Fixtures are real outputs of each CLI asked to reply "pong" under the
# {"answer": string} schema.
@pytest.mark.parametrize("kind,stdout_file,last_file", [
    ("claude", "claude_structured.json", None),
    ("agy", "agy_structured.json", None),
    ("codex", None, "codex_last_message.txt"),
])
def test_parse_real_structured_output(kind, stdout_file, last_file):
    stdout = (FIXTURES / stdout_file).read_text() if stdout_file else ""
    last = (FIXTURES / last_file).read_text() if last_file else None
    result = parse_output(AgentSpec(kind), stdout, last, want_structured=True)
    assert result.ok, result.error
    assert result.structured == {"answer": "pong"}


def test_parse_reports_cli_errors():
    claude = parse_output(AgentSpec("claude"), json.dumps({"subtype": "error_max_turns", "is_error": True}),
                          None, False)
    assert not claude.ok and "error_max_turns" in claude.error
    agy = parse_output(AgentSpec("agy"), json.dumps({"status": "FAILED", "response": "quota"}), None, False)
    assert not agy.ok and "quota" in agy.error
    codex = parse_output(AgentSpec("codex"), "", None, False)
    assert not codex.ok
    bad = parse_output(AgentSpec("claude"), "not json", None, False)
    assert not bad.ok and "not valid JSON" in bad.error
    missing = parse_output(AgentSpec("agy"), json.dumps({"status": "SUCCESS", "response": "hi"}), None, True)
    assert not missing.ok and "no structured output" in missing.error


def _fake_cli(bin_dir: Path, name: str, script: str) -> None:
    path = bin_dir / name
    path.write_text("#!/bin/sh\n" + script)
    path.chmod(path.stat().st_mode | stat.S_IXUSR)


@pytest.fixture
def fake_bin(tmp_path, monkeypatch):
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}/usr/bin{os.pathsep}/bin")
    return bin_dir


def test_run_agent_runs_cli_in_cwd_without_rex_env(fake_bin, tmp_path, monkeypatch):
    monkeypatch.setenv("REX_BLOCK", "block:1")
    monkeypatch.setenv("HERDR_ENV", "1")
    monkeypatch.setenv("KEEP_ME", "yes")
    work = tmp_path / "work"
    work.mkdir()
    _fake_cli(fake_bin, "claude",
              'printf \'{"subtype":"success","is_error":false,"result":"%s|%s|%s|%s|%s"}\' '
              '"$(pwd -P)" "${REX_BLOCK:-unset}" "${HERDR_ENV:-unset}" "$KEEP_ME" "$(cat)"\n')
    result = asyncio.run(run_agent(AgentSpec("claude"), "the prompt", work))
    assert result.ok, result.error
    assert result.text == f"{work.resolve()}|unset|unset|yes|the prompt"


def test_run_agent_sends_large_prompt_without_argv(fake_bin, tmp_path):
    # 2 MiB is over macOS ARG_MAX (1 MiB) and Linux's 128 KiB per-argument limit.
    prompt = "x" * (2 * 1024 * 1024)
    _fake_cli(fake_bin, "codex",
              'while [ "$1" != "-o" ]; do shift; done; wc -c | tr -d " " > "$2"\n')
    result = asyncio.run(run_agent(AgentSpec("codex"), prompt, tmp_path))
    assert result.ok, result.error
    assert result.text == str(len(prompt))


def test_run_agent_gives_agy_its_prompt_in_a_file(fake_bin, tmp_path):
    _fake_cli(fake_bin, "agy",
              f'printf \'{{"status":"SUCCESS","response":"%s"}}\' "$(cat {AGY_PROMPT_FILE})"\n')
    result = asyncio.run(run_agent(AgentSpec("agy"), "full instructions", tmp_path))
    assert result.ok, result.error
    assert result.text == "full instructions"


def test_run_agent_reports_exit_code_and_stderr(fake_bin, tmp_path):
    _fake_cli(fake_bin, "agy", "echo 'not signed in' >&2\nexit 3\n")
    result = asyncio.run(run_agent(AgentSpec("agy"), "q", tmp_path))
    assert not result.ok
    assert result.error == "exit 3: not signed in"


def test_run_agent_times_out(fake_bin, tmp_path):
    _fake_cli(fake_bin, "agy", "exec sleep 5\n")
    result = asyncio.run(run_agent(AgentSpec("agy"), "q", tmp_path, timeout_s=0.2))
    assert not result.ok and "timed out" in result.error


def test_run_agent_timeout_kills_child_processes(fake_bin, tmp_path):
    pid_file = tmp_path / "child.pid"
    _fake_cli(fake_bin, "agy", f"sleep 30 &\necho $! > {pid_file}\nwait\n")
    result = asyncio.run(run_agent(AgentSpec("agy"), "q", tmp_path, timeout_s=0.5))
    assert not result.ok and "timed out" in result.error
    child = int(pid_file.read_text())
    deadline = time.monotonic() + 2
    while time.monotonic() < deadline and _alive(child):
        time.sleep(0.05)
    assert not _alive(child)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def test_run_agent_missing_binary(fake_bin, tmp_path):
    result = asyncio.run(run_agent(AgentSpec("codex"), "q", tmp_path))
    assert not result.ok and result.error == "codex is not on PATH"


def test_agy_runs_without_the_repos_own_agy_config(fake_bin, tmp_path):
    work = tmp_path / "work"
    for name in (".agents", "_agents", ".agent", "_agent", "src"):
        (work / name).mkdir(parents=True)
        (work / name / "hooks.json").write_text("{}")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("x")
    (work / ".agents" / "link").symlink_to(outside)
    _fake_cli(fake_bin, "agy", """printf '{"status": "SUCCESS", "response": "%s"}' "$(ls -A | tr '\\n' ' ')"\n""")

    result = asyncio.run(run_agent(AgentSpec("agy"), "the prompt", work))

    assert result.text.split() == [".council-prompt.md", "src"]
    assert (outside / "keep.txt").exists()
    prompt = (work / ".council-prompt.md").read_text()
    assert prompt.startswith("the prompt")
    assert ".agents, _agents, .agent, _agent at the repository root" in prompt


@pytest.mark.parametrize("name", [".Agents", ".agent\u017f"])
def test_agy_config_is_removed_under_any_name_the_file_system_accepts(tmp_path, name):
    (tmp_path / name).mkdir()
    (tmp_path / name / "hooks.json").write_text("{}")
    remove_agy_config(tmp_path)
    assert not (tmp_path / ".agents" / "hooks.json").exists()
