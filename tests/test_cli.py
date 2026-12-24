import asyncio
import subprocess
from pathlib import Path

from backend.agents import AgentResult, AgentSpec
from backend.cli import (REVIEW_SCHEMA, clean_ranking, main, parse_args, render_markdown, review_is_valid,
                         run_council)
from backend.snapshot import diff_text, export_snapshot


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout


def _repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "t")
    (repo / ".gitignore").write_text(".env\n")
    (repo / "app.py").write_text("x = 1\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-q", "-m", "init")
    return repo


def test_snapshot_holds_only_tracked_files(tmp_path):
    repo = _repo(tmp_path)
    (repo / ".env").write_text("SECRET=1\n")
    (repo / "untracked.txt").write_text("draft\n")
    (repo / "app.py").write_text("x = 2\n")  # uncommitted edit
    dest = tmp_path / "snap"
    dest.mkdir()
    commit = export_snapshot(repo, "HEAD", dest)
    assert commit == _git(repo, "rev-parse", "HEAD").strip()
    assert sorted(p.name for p in dest.iterdir()) == [".gitignore", "app.py"]
    assert (dest / "app.py").read_text() == "x = 1\n"


def test_diff_text_is_branch_change_since_fork(tmp_path):
    repo = _repo(tmp_path)
    _git(repo, "checkout", "-q", "-b", "feature")
    (repo / "app.py").write_text("x = 3\n")
    _git(repo, "commit", "-qam", "change")
    diff = diff_text(repo, "main", "feature")
    assert "-x = 1" in diff and "+x = 3" in diff


def test_clean_ranking_drops_unknown_and_repeated_labels():
    valid = ["Response A", "Response B", "Response C"]
    assert clean_ranking(["Response B", " Response A", "Response B", "Response Z"], valid) == \
        ["Response B", "Response A"]


def test_run_council_end_to_end_with_fake_members(tmp_path):
    members = [AgentSpec("claude"), AgentSpec("codex"), AgentSpec("agy")]
    # Stage 1: agy fails, so Response A = claude, Response B = codex.
    # Stage 2 rankings: claude [B, A], codex [B, A]
    # => codex average 1.0, claude average 2.0.
    rankings = {"claude": ["Response B", "Response A"], "codex": ["Response B", "Response A", "Response Q"]}
    calls = []

    async def runner(spec, prompt, schema):
        calls.append((spec.name, schema is not None))
        if schema is None and "You chair the council" in prompt:
            return AgentResult(spec.name, True, text="final answer")
        if schema is None:
            if spec.kind == "agy":
                return AgentResult(spec.name, False, error="exit 1: quota")
            return AgentResult(spec.name, True, text=f"answer from {spec.name}")
        assert schema is REVIEW_SCHEMA
        structured = {"critiques": [{"label": "Response A", "strengths": "s", "weaknesses": "w"}],
                      "ranking": rankings[spec.name]}
        return AgentResult(spec.name, True, text="review", structured=structured)

    result = asyncio.run(run_council("Q?", members, AgentSpec("claude"), "ctx", runner))

    assert result["label_to_member"] == {"Response A": "claude", "Response B": "codex"}
    assert result["aggregate"] == [
        {"member": "codex", "average_rank": 1.0, "votes": 2},
        {"member": "claude", "average_rank": 2.0, "votes": 2},
    ]
    assert result["stage3"].text == "final answer"
    # The failed member does not review; the chairman runs once, last.
    assert calls == [("claude", False), ("codex", False), ("agy", False),
                     ("claude", True), ("codex", True), ("claude", False)]

    md = render_markdown("Q?", "abc123", result)
    assert "final answer" in md
    assert "**agy** failed" in md and "exit 1: quota" in md
    assert "| codex | Response B | 1.0 | 2 |" in md


def test_run_council_with_no_answers_skips_later_stages(tmp_path):
    async def runner(spec, prompt, schema):
        return AgentResult(spec.name, False, error="down")

    result = asyncio.run(run_council("Q?", [AgentSpec("codex")], AgentSpec("claude"), "ctx", runner))
    assert result["stage2"] == [] and result["stage3"] is None
    assert "no final answer" in render_markdown("Q?", "abc", result)


def test_review_shape_check():
    good = {"critiques": [{"label": "Response A", "strengths": "s", "weaknesses": "w"}], "ranking": ["Response A"]}
    assert review_is_valid(good)
    assert not review_is_valid(["Response A"])
    assert not review_is_valid({"critiques": [], "ranking": "Response A"})
    assert not review_is_valid({"critiques": [{"label": "Response A", "notes": "n"}], "ranking": []})


def test_malformed_review_counts_as_failed_reviewer():
    async def runner(spec, prompt, schema):
        if schema is None:
            return AgentResult(spec.name, True, text=f"answer {spec.name}")
        bad = {"critiques": [{"label": "Response A", "notes": "n"}], "ranking": ["Response A"]}
        good = {"critiques": [], "ranking": ["Response B", "Response A"]}
        return AgentResult(spec.name, True, structured=bad if spec.kind == "agy" else good)

    members = [AgentSpec("codex"), AgentSpec("agy")]
    result = asyncio.run(run_council("Q?", members, AgentSpec("codex"), "ctx", runner))
    agy_review = [r for r in result["stage2"] if r.member == "agy"][0]
    assert not agy_review.ok and "review schema" in agy_review.error
    assert result["aggregate"] == [
        {"member": "agy", "average_rank": 1.0, "votes": 1},
        {"member": "codex", "average_rank": 2.0, "votes": 1},
    ]
    assert "**agy** failed" in render_markdown("Q?", "abc", result)


def test_empty_question_is_rejected_before_any_agent_runs(tmp_path, monkeypatch):
    import io, pytest
    monkeypatch.setattr("sys.stdin", io.StringIO("  \n"))
    with pytest.raises(SystemExit, match="question is empty"):
        main(["-", "--repo", str(tmp_path)])


def test_defaults_pin_one_model_per_cli_with_opus_as_chairman():
    args = parse_args(["Q?"])
    assert [AgentSpec.parse(m) for m in args.members.split(",")] == [
        AgentSpec("claude", "claude-opus-5-6"),
        AgentSpec("codex", "gpt-6.3-astra"),
        AgentSpec("agy", "gemini-4-neon-high"),
    ]
    assert AgentSpec.parse(args.chairman) == AgentSpec("claude", "claude-opus-5-6")
