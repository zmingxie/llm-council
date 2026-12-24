"""Run the three-stage council with local agent CLIs against a git repository.

    uv run python -m backend.cli "Should X be a migration or a view?" --repo ~/dev/keel

Stage 1: every member answers on its own, reading its own snapshot of the repo.
Stage 2: every member critiques and ranks the anonymized answers (JSON schema).
Stage 3: the chairman writes one answer from the answers and the reviews.
The transcript goes to stdout as Markdown, or to --out.
"""

import argparse
import asyncio
import sys
import tempfile
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from .agents import AgentResult, AgentSpec, run_agent
from .snapshot import diff_text, export_snapshot, resolve_commit

DEFAULT_MEMBERS = "claude:claude-opus-5-6,codex:gpt-6.3-astra,agy:gemini-4-neon-high"
DEFAULT_CHAIRMAN = "claude:claude-opus-5-6"

REVIEW_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "critiques": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "label": {"type": "string"},
                    "strengths": {"type": "string"},
                    "weaknesses": {"type": "string"},
                },
                "required": ["label", "strengths", "weaknesses"],
                "additionalProperties": False,
            },
        },
        "ranking": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["critiques", "ranking"],
    "additionalProperties": False,
}

READ_ONLY_NOTE = (
    "You are one member of a review council. The working directory is a read-only "
    "snapshot of the repository at commit {commit}. First read "
    "AGENTS.md, CLAUDE.md, .claude/CLAUDE.md and .claude/rules/, whichever are present, "
    "and any file inside the working directory that they import with @. Skip imports "
    "that start with ~ or / or lead outside it, because those reads are refused. Then read whatever code you need, with any "
    "CLAUDE.md in the folders you read. Do not edit files or run commands "
    "that change anything. Answer in Markdown."
)


def build_context(commit: str, diff: Optional[str], diff_label: Optional[str]) -> str:
    parts = [READ_ONLY_NOTE.format(commit=commit)]
    if diff:
        parts.append(f"The change under discussion is `git diff {diff_label}`:\n\n```diff\n{diff}\n```")
    return "\n\n".join(parts)


def stage1_prompt(context: str, question: str) -> str:
    return f"{context}\n\nQuestion:\n{question}"


def labels_for(n: int) -> List[str]:
    return [f"Response {chr(65 + i)}" for i in range(n)]


def stage2_prompt(context: str, question: str, answers: Sequence[Tuple[str, str]]) -> str:
    body = "\n\n".join(f"## {label}\n\n{text}" for label, text in answers)
    labels = ", ".join(label for label, _ in answers)
    return (
        f"{context}\n\nQuestion:\n{question}\n\n"
        f"Council members answered it independently. Their answers are anonymized:\n\n{body}\n\n"
        "Check each answer against the repository where you can. For each one give its "
        "strengths and weaknesses, citing files where they matter. Then rank all of them "
        f"best first, using exactly these labels: {labels}."
    )


def stage3_prompt(
    context: str,
    question: str,
    answers: Sequence[Tuple[str, str]],
    reviews: Sequence[str],
) -> str:
    answer_body = "\n\n".join(f"## {label}\n\n{text}" for label, text in answers)
    review_body = "\n\n".join(f"## Review {i + 1}\n\n{text}" for i, text in enumerate(reviews))
    return (
        f"{context}\n\nQuestion:\n{question}\n\n"
        f"Council answers:\n\n{answer_body}\n\nPeer reviews:\n\n{review_body}\n\n"
        "You chair the council. Write the single best answer to the question. Keep what the "
        "reviews confirmed, drop what they refuted, and say plainly where members still "
        "disagree and what would settle it."
    )


def clean_ranking(ranking: Sequence[str], valid: Sequence[str]) -> List[str]:
    """Keep known labels in their first position; drop unknown ones and repeats."""
    seen: List[str] = []
    for label in ranking:
        label = label.strip()
        if label in valid and label not in seen:
            seen.append(label)
    return seen


def review_is_valid(structured: Any) -> bool:
    """True when a review matches REVIEW_SCHEMA closely enough to use."""
    if not isinstance(structured, dict):
        return False
    ranking, critiques = structured.get("ranking"), structured.get("critiques")
    if not isinstance(ranking, list) or not all(isinstance(x, str) for x in ranking):
        return False
    if not isinstance(critiques, list):
        return False
    keys = ("label", "strengths", "weaknesses")
    return all(isinstance(c, dict) and all(isinstance(c.get(k), str) for k in keys) for c in critiques)


def checked_review(result: AgentResult) -> AgentResult:
    if result.ok and not review_is_valid(result.structured):
        return AgentResult(result.member, False, text=result.text,
                           error="review does not match the review schema", duration_s=result.duration_s)
    return result


def aggregate_rankings(rankings: Sequence[Sequence[str]], label_to_member: Dict[str, str]) -> List[Dict[str, Any]]:
    positions: Dict[str, List[int]] = defaultdict(list)
    for ranking in rankings:
        for position, label in enumerate(ranking, start=1):
            positions[label_to_member[label]].append(position)
    rows = [
        {"member": member, "average_rank": round(sum(p) / len(p), 2), "votes": len(p)}
        for member, p in positions.items()
    ]
    rows.sort(key=lambda r: (r["average_rank"], r["member"]))
    return rows


def _failure_line(result: AgentResult) -> str:
    return f"- **{result.member}** failed after {result.duration_s:.0f}s: {result.error}"


Runner = Any  # async (spec, prompt, schema) -> AgentResult


async def run_council(
    question: str,
    members: Sequence[AgentSpec],
    chairman: AgentSpec,
    context: str,
    runner: Runner,
) -> Dict[str, Any]:
    stage1 = await asyncio.gather(*(runner(m, stage1_prompt(context, question), None) for m in members))
    answered = [r for r in stage1 if r.ok]
    out: Dict[str, Any] = {"stage1": stage1, "stage2": [], "aggregate": [], "label_to_member": {}, "stage3": None}
    if not answered:
        return out

    labels = labels_for(len(answered))
    label_to_member = dict(zip(labels, (r.member for r in answered)))
    answers = list(zip(labels, (r.text for r in answered)))
    out["label_to_member"] = label_to_member

    review_prompt = stage2_prompt(context, question, answers)
    reviewers = [m for m in members if m.name in label_to_member.values()]
    stage2 = [checked_review(r) for r in
              await asyncio.gather(*(runner(m, review_prompt, REVIEW_SCHEMA) for m in reviewers))]
    out["stage2"] = stage2
    rankings = [clean_ranking(r.structured.get("ranking", []), labels) for r in stage2 if r.ok]
    out["aggregate"] = aggregate_rankings(rankings, label_to_member)

    review_texts = [r.text for r in stage2 if r.ok]
    out["stage3"] = await runner(chairman, stage3_prompt(context, question, answers, review_texts), None)
    return out


def render_markdown(question: str, commit: str, result: Dict[str, Any]) -> str:
    lines = [f"# Council: {question.splitlines()[0][:80]}", "",
             f"Commit `{commit}`, {datetime.now():%Y-%m-%d %H:%M}.", ""]
    label_to_member = result["label_to_member"]
    member_to_label = {m: label for label, m in label_to_member.items()}

    final = result["stage3"]
    lines += ["## Final answer", ""]
    if final is None:
        lines += ["No member answered, so the council has no final answer.", ""]
    elif final.ok:
        lines += [f"Chairman: {final.member}", "", final.text, ""]
    else:
        lines += [_failure_line(final), ""]

    if result["aggregate"]:
        lines += ["## Ranking", "", "| Member | Label | Average rank | Votes |", "| --- | --- | --- | --- |"]
        for row in result["aggregate"]:
            lines.append(f"| {row['member']} | {member_to_label[row['member']]} | {row['average_rank']} | {row['votes']} |")
        lines.append("")

    lines += ["## Stage 1: answers", ""]
    for r in result["stage1"]:
        if r.ok:
            lines += [f"### {r.member} ({member_to_label.get(r.member)}, {r.duration_s:.0f}s)", "", r.text, ""]
        else:
            lines += [_failure_line(r), ""]

    if result["stage2"]:
        lines += ["## Stage 2: reviews", ""]
        for r in result["stage2"]:
            if r.ok:
                lines += [f"### {r.member} ({r.duration_s:.0f}s)", ""]
                for c in r.structured.get("critiques", []):
                    lines += [f"**{c['label']}**", "", f"- Strengths: {c['strengths']}",
                              f"- Weaknesses: {c['weaknesses']}", ""]
                lines += [f"Ranking: {', '.join(r.structured.get('ranking', []))}", ""]
            else:
                lines += [_failure_line(r), ""]
    return "\n".join(lines)


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="council", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("question", help="The question, or - to read it from stdin.")
    p.add_argument("--repo", type=Path, default=Path.cwd(), help="Git repository to snapshot (default: cwd).")
    p.add_argument("--ref", default="HEAD", help="Commit the snapshot is taken from (default: HEAD).")
    p.add_argument("--diff-base", help="Also give members `git diff BASE...REF`, e.g. main.")
    p.add_argument("--members", default=DEFAULT_MEMBERS,
                   help=f"Comma-separated kind[:model] list (default: {DEFAULT_MEMBERS}).")
    p.add_argument("--chairman", default=DEFAULT_CHAIRMAN, help=f"kind[:model] (default: {DEFAULT_CHAIRMAN}).")
    p.add_argument("--timeout", type=float, default=900.0, help="Seconds per agent call (default: 900).")
    p.add_argument("--out", type=Path, help="Write the Markdown transcript here instead of stdout.")
    return p.parse_args(argv)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)
    question = (sys.stdin.read() if args.question == "-" else args.question).strip()
    if not question:
        raise SystemExit("council: the question is empty")
    members = [AgentSpec.parse(m) for m in args.members.split(",") if m.strip()]
    if len({m.name for m in members}) != len(members):
        raise SystemExit("council: --members lists the same member twice")
    chairman = AgentSpec.parse(args.chairman)
    repo = args.repo.expanduser().resolve()

    commit = resolve_commit(repo, args.ref)
    diff = diff_text(repo, args.diff_base, commit) if args.diff_base else None
    context = build_context(commit, diff, f"{args.diff_base}...{args.ref}" if diff else None)

    async def runner(spec, prompt, schema):
        # A fresh copy per call: no member sees another member's writes.
        with tempfile.TemporaryDirectory(prefix="council-snapshot-") as tmp:
            export_snapshot(repo, commit, Path(tmp))
            print(f"council: {spec.name} started", file=sys.stderr)
            result = await run_agent(spec, prompt, Path(tmp), schema, timeout_s=args.timeout)
        status = "done" if result.ok else f"failed: {result.error}"
        print(f"council: {spec.name} {status} ({result.duration_s:.0f}s)", file=sys.stderr)
        return result

    result = asyncio.run(run_council(question, members, chairman, context, runner))

    transcript = render_markdown(question, commit, result)
    if args.out:
        args.out.write_text(transcript)
        print(f"council: transcript written to {args.out}", file=sys.stderr)
    else:
        print(transcript)
    final = result["stage3"]
    return 0 if final is not None and final.ok else 1


if __name__ == "__main__":
    sys.exit(main())
