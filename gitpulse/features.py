"""Measure every commit in a git repository.

The same code builds the training data and scores new commits, so the model
always sees numbers that were calculated in exactly the same way.

History is read once, oldest commit first. Each commit is measured using only
what happened before it, and only then added to the running history.
"""

from __future__ import annotations

import math
import secrets
import subprocess
from bisect import bisect_left
from collections import defaultdict
from dataclasses import dataclass, field

SECONDS_PER_DAY = 86_400
RECENT_DAYS = 90

FEATURES = {
    "lines_added": "Lines added",
    "lines_deleted": "Lines deleted",
    "files_changed": "Files changed",
    "directories_changed": "Folders changed",
    "subsystems_changed": "Top-level folders changed",
    "change_spread": "How evenly the change is spread over its files (entropy)",
    "file_size_before": "Average size of the changed files before this commit, in lines",
    "previous_developers": "Different people who changed these files before",
    "days_since_last_change": "Average days since these files were last changed",
    "previous_changes": "Average number of earlier commits to these files",
    "author_commits": "Author's earlier commits in this repository",
    "author_recent_commits": f"Author's commits in the last {RECENT_DAYS} days",
    "author_subsystem_commits": "Author's earlier commits in the same top-level folders",
}
FEATURE_NAMES = list(FEATURES)


class GitError(RuntimeError):
    """Git could not read the repository or the commit."""


@dataclass
class FileChange:
    path: str
    added: int
    deleted: int
    old_path: str | None = None


@dataclass
class Commit:
    sha: str
    time: int
    author: str  # in small letters, so "Asha" and "asha" count as one person
    author_name: str  # as written, for showing to people
    subject: str
    changes: list[FileChange]
    features: dict[str, float] = field(default_factory=dict)


@dataclass
class _FileHistory:
    developers: set[str] = field(default_factory=set)
    changes: int = 0
    last_time: int | None = None
    lines: int = 0

    def copy(self) -> "_FileHistory":
        return _FileHistory(set(self.developers), self.changes, self.last_time, self.lines)


def run_git(repo: str, *args: str) -> bytes:
    result = subprocess.run(["git", "-C", repo, *args], capture_output=True)
    if result.returncode != 0:
        raise GitError(result.stderr.decode("utf-8", "replace").strip())
    return result.stdout


def resolve_commit(repo: str, ref: str) -> str:
    """Turn a branch, tag or short id into a full commit id."""
    return run_git(
        repo, "rev-parse", "--verify", "--quiet", "--end-of-options", ref + "^{commit}"
    ).decode().strip()


def measure_history(repo: str, ref: str = "HEAD") -> list[Commit]:
    """Return every non-merge commit reachable from ``ref``, oldest first."""
    sha = resolve_commit(repo, ref)
    commits = _read_log(repo, sha)
    _add_features(commits)
    return commits


def _read_log(repo: str, sha: str) -> list[Commit]:
    # A random marker cannot be imitated by a commit message or a file name.
    marker = secrets.token_hex(16)
    raw = run_git(
        repo, "-c", "diff.renameLimit=1000", "log", "--reverse", "--date-order",
        "--no-merges", "--no-ext-diff", "--no-textconv", "--numstat", "-M", "-z",
        f"--format={marker}%H%x00%ct%x00%aN%x00%s%x00", sha,
    ).decode("utf-8", "replace")
    return [_parse_commit(record) for record in raw.split(marker)[1:]]


def _parse_commit(record: str) -> Commit:
    sha, time, author, subject, rest = record.split("\0", 4)
    changes = []
    parts = iter(rest.split("\0"))
    for part in parts:
        columns = part.lstrip("\n").split("\t", 2)
        if len(columns) < 3:
            continue
        # Binary files show "-" instead of line counts.
        added, deleted = (0 if c == "-" else int(c) for c in columns[:2])
        if columns[2]:
            changes.append(FileChange(columns[2], added, deleted))
        else:  # A rename puts the old and new path in the next two parts.
            old_path, new_path = next(parts), next(parts)
            changes.append(FileChange(new_path, added, deleted, old_path))
    return Commit(sha, int(time), author.strip().lower(), author.strip(), subject, changes)


def _folder(path: str) -> str:
    return path.rpartition("/")[0]


def _subsystem(path: str) -> str:
    return path.partition("/")[0] if "/" in path else ""


def _entropy(sizes: list[int]) -> float:
    total = sum(sizes)
    return sum(-s / total * math.log2(s / total) for s in sizes if s) if total else 0.0


def _add_features(commits: list[Commit]) -> None:
    files: dict[str, _FileHistory] = {}
    author_times: dict[str, list[int]] = defaultdict(list)
    author_subsystems: dict[tuple[str, str], int] = defaultdict(int)

    for commit in commits:
        changes = commit.changes
        author, now = commit.author, commit.time
        times = author_times[author]
        subsystems = {_subsystem(c.path) for c in changes}

        if changes:
            for c in changes:
                if c.old_path in files:
                    files[c.path] = files[c.old_path].copy()
            known = [files[c.path] for c in changes if c.path in files]
            days = [max(0, now - f.last_time) / SECONDS_PER_DAY for f in known]
            count = len(changes)
            commit.features = {
                "lines_added": sum(c.added for c in changes),
                "lines_deleted": sum(c.deleted for c in changes),
                "files_changed": count,
                "directories_changed": len({_folder(c.path) for c in changes}),
                "subsystems_changed": len(subsystems),
                "change_spread": _entropy([c.added + c.deleted for c in changes]),
                "file_size_before": sum(f.lines for f in known) / count,
                "previous_developers": len(set().union(*(f.developers for f in known))),
                "days_since_last_change": sum(days) / len(days) if days else 0.0,
                "previous_changes": sum(f.changes for f in known) / count,
                "author_commits": len(times),
                "author_recent_commits": len(times)
                - bisect_left(times, now - RECENT_DAYS * SECONDS_PER_DAY),
                "author_subsystem_commits": sum(
                    author_subsystems[author, s] for s in subsystems
                ) / len(subsystems),
            }

        # Only now does this commit become part of the history.
        for c in changes:
            history = files.setdefault(c.path, _FileHistory())
            history.developers.add(author)
            history.changes += 1
            history.last_time = max(now, history.last_time or 0)
            history.lines = max(0, history.lines + c.added - c.deleted)
        for s in subsystems:
            author_subsystems[author, s] += 1
        # Clocks can run backwards between branches; keep the list sorted.
        times.append(max(now, times[-1]) if times else now)
