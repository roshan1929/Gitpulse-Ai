"""Put the results of one scan together: files, links, findings and the Health Index."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

from gitpulse.features import Commit
from gitpulse.health import (
    FileHealth, Settings, health_index, health_status, history_signals, score_files,
    security_signal,
)
from gitpulse.project_files import ProjectFiles, find_links
from gitpulse.security import Check, Finding


@dataclass
class ScannedFile:
    scores: FileHealth
    package: str
    lines: int
    state: str  # infected, exposed, unwell or fine


@dataclass
class Checkup:
    formula_version: str
    status: str                       # healthy, needs attention, unwell, incomplete, not calculated
    index: float | None = None
    details: dict = field(default_factory=dict)
    files: list[ScannedFile] = field(default_factory=list)
    links: set[tuple[str, str]] = field(default_factory=set)
    findings: list[Finding] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


def make_checkup(project: ProjectFiles, history: list[Commit], results: list[dict], now: int,
                 code: Check, libraries: Check, settings: Settings) -> Checkup:
    """``results`` are the scored commits and ``now`` is the time of the newest commit."""
    checks = {"code": code, "libraries": libraries}
    checkup = Checkup(
        settings.version, "not calculated",
        findings=code.findings + libraries.findings,
        warnings=[c.note for c in checks.values() if c.note],
        details={
            "checks": {name: {"status": c.status, "version": c.version, "note": c.note}
                       for name, c in checks.items()},
            "settings": settings.values,
        })
    if project.too_large:
        checkup.warnings.append(
            f"{project.too_large} very large Java file(s) were left out of the health check.")
    if not project.java:
        checkup.warnings.append("There are no Java files to judge, so there is no Health Index.")
        return checkup

    severities = defaultdict(list)
    for finding in code.findings:
        severities[finding.path].append(finding.severity)
    signals = history_signals({f.path: f.lines for f in project.java}, history,
                              {r["commit"]: r["risk"] for r in results}, now, settings)
    scores = [
        FileHealth(f.path, security_signal(severities[f.path], settings), *signals[f.path],
                   has_high_finding="high" in severities[f.path])
        for f in project.java
    ]
    checkup.links = find_links(project.java)
    score_files(scores, checkup.links, settings)
    checkup.files = [ScannedFile(s, f.package, f.lines, _state(s, settings))
                     for s, f in zip(scores, project.java)]

    index = health_index(scores, [f.severity for f in libraries.findings], settings)
    checkup.index = round(index.value, 1)
    checkup.details |= {
        "average": round(index.average, 1),
        "worst": round(index.worst, 1),
        "library_points": index.library_points,
        "lost": {name: round(points, 1) for name, points in index.lost.items()},
    }
    if index.limited:
        checkup.warnings.append("The Health Index is held down because at least one file has a "
                                "high security finding.")
    if any(c.status == "failed" for c in checks.values()):
        checkup.status = "incomplete"  # a missing check hides problems, so do not call it healthy
        checkup.warnings.append("A security check is missing, so the real Health Index may be lower.")
    else:
        checkup.status = health_status(index.value, settings)
    return checkup


def _state(scores: FileHealth, settings: Settings) -> str:
    if scores.security:
        return "infected"
    if scores.exposure >= settings.spread["exposed_from"]:
        return "exposed"
    return "unwell" if scores.health < settings.repository["attention_from"] else "fine"
