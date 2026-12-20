"""Disposable, tracked-files-only copies of a git repository for council runs."""

import io
import subprocess
import tarfile
from pathlib import Path


def _git(repo: Path, *args: str) -> bytes:
    result = subprocess.run(["git", "-C", str(repo), *args], capture_output=True)
    if result.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed in {repo}: {result.stderr.decode().strip()}")
    return result.stdout


def resolve_commit(repo: Path, ref: str) -> str:
    return _git(repo, "rev-parse", "--verify", f"{ref}^{{commit}}").decode().strip()


def export_snapshot(repo: Path, ref: str, dest: Path) -> str:
    """Extract the tracked files of `ref` into `dest` and return the commit id.

    Ignored and untracked files (.env, local data) are never copied, and the
    copy has no .git, so an agent that writes to it cannot touch the repo.
    """
    commit = resolve_commit(repo, ref)
    archive = _git(repo, "archive", "--format=tar", commit)
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        tar.extractall(dest, filter="data")
    return commit


def diff_text(repo: Path, base: str, ref: str) -> str:
    """Return `git diff base...ref`, the change a branch makes since it forked."""
    return _git(repo, "diff", f"{base}...{ref}").decode(errors="replace")
