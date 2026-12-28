"""The health formulas: file health, how harm spreads, the Health Index and the fix order.

Nothing here reads a repository or a database, so every number can be checked by
hand. The weights are in health_settings.toml.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
import tomllib
from bisect import bisect_left
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from gitpulse.features import SECONDS_PER_DAY, Commit

SETTINGS_FILE = Path(__file__).with_name("health_settings.toml")
METHOD = 1  # raise this when the code below changes what a score means
SIGNALS = ("security", "recent_risk", "hotspot", "bug_history")

# A rough guess: the message is all we have.
BUG_FIX = re.compile(r"\b(fix(e[sd]|ing)?|bug(s|fix|fixes)?)\b", re.IGNORECASE)


@dataclass
class FileHealth:
    path: str
    security: float = 0.0
    recent_risk: float = 0.0
    hotspot: float = 0.0
    bug_history: float = 0.0
    has_high_finding: bool = False
    used_by: int = 0      # files that use this one directly
    reach: int = 0        # files within three steps
    exposure: float = 0.0
    health: float = 100.0
    priority: float = 0.0


@dataclass
class Index:
    value: float
    average: float
    worst: float
    library_points: float
    lost: dict[str, float] = field(default_factory=dict)  # points missing from the average
    limited: bool = False  # a high finding held the index down


class Settings:
    def __init__(self, values: dict):
        for group in ("file_weights", "priority"):
            if not math.isclose(sum(values[group].values()), 1):
                raise ValueError(f"The numbers under [{group}] in the health settings must add up to 1")
        if set(values["file_weights"]) != set(SIGNALS):
            raise ValueError(f"[file_weights] must have exactly: {', '.join(SIGNALS)}")
        self.values = values
        self.weights = values["file_weights"]
        self.signals = values["signals"]
        self.repository = values["repository"]
        self.spread = values["spread"]
        self.priority = values["priority"]
        text = json.dumps(values, sort_keys=True)
        self.version = f"{METHOD}-{hashlib.sha256(text.encode()).hexdigest()[:8]}"


def load_settings(path: Path = SETTINGS_FILE) -> Settings:
    return Settings(tomllib.loads(path.read_text(encoding="utf-8")))


# Step 1: the four signals, each from 0 (no concern) to 1 (serious concern)

def security_signal(severities: list[str], settings: Settings) -> float:
    """Combine findings so that more of them come closer to 1 but never pass it."""
    clean = 1.0
    for severity in severities:
        clean *= 1 - settings.signals[f"{severity}_finding"]
    return 1 - clean


def history_signals(sizes: dict[str, int], history: list[Commit], risks: dict[str, float],
                    now: int, settings: Settings) -> dict[str, tuple[float, float, float]]:
    """R, H and B for every file. ``sizes`` is lines per file, ``risks`` score per commit."""
    past = _commits_per_file(history)
    options = settings.signals
    since = now - options["hotspot_days"] * SECONDS_PER_DAY
    recent, changes, bugs = {}, {}, {}
    for path in sizes:
        commits = past.get(path, [])
        scored = [risks[c.sha] for c in commits if c.sha in risks][-options["recent_commits"]:]
        recent[path] = sum(scored) / len(scored) if scored else 0.0
        changes[path] = sum(c.time >= since for c in commits)
        fixes = sum(bool(BUG_FIX.search(c.subject)) for c in commits)
        bugs[path] = min(1.0, fixes / options["bug_fixes_for_full_score"])
    change_rank, size_rank = _ranks(changes), _ranks(sizes)
    return {p: (recent[p], change_rank[p] * size_rank[p], bugs[p]) for p in sizes}


def _commits_per_file(history: list[Commit]) -> dict[str, list[Commit]]:
    """Which commits changed each file, oldest first. Follows renamed files."""
    past: dict[str, list[Commit]] = defaultdict(list)
    for commit in history:
        for change in commit.changes:
            if change.old_path in past:
                past[change.path] = list(past[change.old_path])
        for change in commit.changes:
            past[change.path].append(commit)
    return past


def _ranks(values: dict[str, int]) -> dict[str, float]:
    """The share of other files with a smaller value, so 0 is the lowest and 1 the highest."""
    ordered = sorted(values.values())
    others = max(1, len(ordered) - 1)
    return {key: bisect_left(ordered, value) / others for key, value in values.items()}


# Step 2: health, spread and priority of each file

def score_files(files: list[FileHealth], links: set[tuple[str, str]], settings: Settings) -> None:
    """Fill in health, exposure, reach and priority. A link (a, b) means "a uses b"."""
    users: dict[str, set[str]] = defaultdict(set)
    for user, used in links:
        users[used].add(user)

    by_path = {f.path: f for f in files}
    for f in files:
        f.health = 100 * (1 - sum(settings.weights[s] * getattr(f, s) for s in SIGNALS))
        if f.has_high_finding:
            f.health = min(f.health, settings.signals["high_finding_cap"])
        f.used_by = len(users[f.path])
        f.exposure = max(f.exposure, f.security)
        reached = _steps_to_users(f.path, users, settings.spread["steps"])
        f.reach = len(reached)
        if f.security:
            for path, steps in reached.items():
                other = by_path[path]
                other.exposure = max(other.exposure, f.security * settings.spread["fade"] ** steps)

    furthest = max((f.reach for f in files), default=0) or 1
    p = settings.priority
    for f in files:
        f.priority = 100 * f.security * (
            p["base"] + p["reach"] * f.reach / furthest + p["recent_risk"] * f.recent_risk)


def _steps_to_users(start: str, users: dict[str, set[str]], most: int) -> dict[str, int]:
    """Every file that uses ``start``, directly or through others, and how many steps away."""
    steps: dict[str, int] = {}
    edge = {start}
    for step in range(1, most + 1):
        edge = {u for path in edge for u in users.get(path, ())} - steps.keys() - {start}
        steps.update(dict.fromkeys(edge, step))
    return steps


# Step 3: the whole repository

def health_index(files: list[FileHealth], library_severities: list[str],
                 settings: Settings) -> Index:
    options = settings.repository
    weights = [1 + math.log2(1 + f.used_by) for f in files]
    total = sum(weights)

    def average(values):
        return sum(w * v for w, v in zip(weights, values)) / total

    count = max(1, math.ceil(len(files) * options["worst_files"]))
    worst = sum(sorted(f.health for f in files)[:count]) / count
    points = min(options["most_library_points"], sum(
        options["high_library_points" if s == "high" else "other_library_points"]
        for s in library_severities))
    mean = average([f.health for f in files])
    share = options["average_share"]
    lost = {s: average([100 * settings.weights[s] * getattr(f, s) for f in files]) for s in SIGNALS}
    lost["high_finding_cap"] = max(0.0, 100 - mean - sum(lost.values()))
    value = max(0.0, share * mean + (1 - share) * worst - points)
    limit = options["high_finding_cap"] if any(f.has_high_finding for f in files) else 100
    return Index(min(value, limit), mean, worst, points, lost, limited=value > limit)


def health_status(value: float, settings: Settings) -> str:
    """Judged on the whole number people see, so 80 never reads as "needs attention"."""
    shown = math.floor(value + 0.5)
    if shown >= settings.repository["healthy_from"]:
        return "healthy"
    return "needs attention" if shown >= settings.repository["attention_from"] else "unwell"
