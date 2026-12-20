import asyncio
import json
import os
import stat
from pathlib import Path

import pytest

from backend.agents import AgentSpec, build_command, parse_output, run_agent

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
    argv = build_command(AgentSpec("claude", "sonnet"), "q", tmp_path, SCHEMA, None, None)
    assert argv[:3] == ["claude", "-p", "q"]
    assert argv[argv.index("--permission-mode") + 1] == "dontAsk"
    allowed = argv[argv.index("--allowedTools") + 1: argv.index("--allowedTools") + 4]
    assert allowed == ["Read", "Grep", "Glob"]
    assert json.loads(argv[argv.index("--json-schema") + 1]) == SCHEMA
    assert argv[-2:] == ["--model", "sonnet"]


def test_codex_command_is_read_only_and_prompt_last(tmp_path):
    argv = build_command(AgentSpec("codex", "gpt-5"), "q", tmp_path, SCHEMA,
                         tmp_path / "s.json", tmp_path / "last.txt")
    assert argv[:2] == ["codex", "exec"]
    assert argv[argv.index("-s") + 1] == "read-only"
    assert argv[argv.index("-C") + 1] == str(tmp_path)
    assert argv[argv.index("--output-schema") + 1] == str(tmp_path / "s.json")
    assert argv[argv.index("-o") + 1] == str(tmp_path / "last.txt")
    assert argv[argv.index("-m") + 1] == "gpt-5"
    assert argv[-1] == "q"


def test_agy_command_uses_sandbox_without_schema(tmp_path):
    argv = build_command(AgentSpec("agy"), "q", tmp_path, None, None, None)
    assert argv == ["agy", "-p", "q", "--sandbox", "--output-format", "json"]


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
              'printf \'{"subtype":"success","is_error":false,"result":"%s|%s|%s|%s"}\' '
              '"$(pwd -P)" "${REX_BLOCK:-unset}" "${HERDR_ENV:-unset}" "$KEEP_ME"\n')
    result = asyncio.run(run_agent(AgentSpec("claude"), "q", work))
    assert result.ok, result.error
    assert result.text == f"{work.resolve()}|unset|unset|yes"


def test_run_agent_reports_exit_code_and_stderr(fake_bin, tmp_path):
    _fake_cli(fake_bin, "agy", "echo 'not signed in' >&2\nexit 3\n")
    result = asyncio.run(run_agent(AgentSpec("agy"), "q", tmp_path))
    assert not result.ok
    assert result.error == "exit 3: not signed in"


def test_run_agent_times_out(fake_bin, tmp_path):
    _fake_cli(fake_bin, "agy", "exec sleep 5\n")
    result = asyncio.run(run_agent(AgentSpec("agy"), "q", tmp_path, timeout_s=0.2))
    assert not result.ok and "timed out" in result.error


def test_run_agent_missing_binary(fake_bin, tmp_path):
    result = asyncio.run(run_agent(AgentSpec("codex"), "q", tmp_path))
    assert not result.ok and result.error == "codex is not on PATH"
