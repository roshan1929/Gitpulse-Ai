"""Shape saved results into what each screen needs."""

from __future__ import annotations

from collections import Counter, defaultdict

MAP_FILES = 60
UNHEALTHY_FILES = 20

SIGNALS = {
    "security": "Security findings",
    "recent_risk": "Risky recent commits",
    "hotspot": "Changes often and is large",
    "bug_history": "Needed many bug fixes",
}
SEVERITY_ORDER = {"high": 0, "medium": 1, "low": 2}


def report(scan: dict, files: list[dict], findings: list[dict]) -> dict:
    details = scan["health"]
    return {
        "scan_id": scan["id"],
        "health_index": scan["health_index"],
        "status": details["status"],
        "average": details.get("average"),
        "worst": details.get("worst"),
        "library_points": details.get("library_points"),
        "lost_points": [
            {"signal": name, "label": SIGNALS.get(name, "Limit for files with a high finding"),
             "points": points}
            for name, points in sorted(details.get("lost", {}).items(), key=lambda x: -x[1])],
        "checks": details["checks"],
        "files": len(files),
        "states": {s: 0 for s in ("infected", "exposed", "unwell", "fine")}
        | Counter(f["state"] for f in files),
        "findings": {s: 0 for s in SEVERITY_ORDER}
        | Counter(f["severity"] for f in findings if f["file_id"]),
        "libraries": {s: 0 for s in SEVERITY_ORDER}
        | Counter(f["severity"] for f in findings if f["library"]),
        "commits": scan["levels"],
        "warnings": scan["warnings"],
        "model_version": scan["model_version"],
        "formula_version": scan["formula_version"],
    }


def body_map(files: list[dict], links: list[tuple[int, int]], package: str | None) -> dict:
    """The most important files, or those of one package, and the links between them."""
    packages = defaultdict(list)
    for f in files:
        packages[f["package"]].append(f)
    wanted = files if package is None else packages.get(package, [])
    shown = sorted(wanted, key=lambda f: (
        -f["priority"], -f["exposure"], f["health"], -f["used_by"], f["path"]))[:MAP_FILES]
    ids = {f["id"] for f in shown}
    return {
        "total_files": len(wanted),
        "files": shown,
        "links": [{"from_file_id": a, "to_file_id": b} for a, b in links if a in ids and b in ids],
        "packages": [
            {"name": name, "files": len(members),
             "average_health": round(sum(f["health"] for f in members) / len(members), 1),
             "lowest_health": min(f["health"] for f in members),
             "infected": sum(f["state"] == "infected" for f in members)}
            for name, members in sorted(packages.items())],
    }


def diagnosis(scan: dict, file: dict, files: list[dict], links: list[tuple[int, int]],
              findings: list[dict], commits: list[dict]) -> dict:
    by_id = {f["id"]: f for f in files}
    weights = scan["health"]["settings"]["file_weights"]

    def brief(ids):
        return sorted(({k: by_id[i][k] for k in ("id", "path", "state")} for i in ids),
                      key=lambda f: f["path"])

    return {
        **file,
        "signals": [
            {"signal": name, "label": label, "value": file[name], "weight": weights[name],
             "points_lost": round(100 * weights[name] * file[name], 1)}
            for name, label in SIGNALS.items()],
        "findings": [f for f in findings if f["file_id"] == file["id"]],
        "uses": brief(b for a, b in links if a == file["id"]),
        "used_by_files": brief(a for a, b in links if b == file["id"]),
        "commits": commits,
    }


def treatment(scan: dict, files: list[dict], findings: list[dict]) -> dict:
    """What to fix first. Libraries and files without findings have their own lists."""
    per_file = defaultdict(list)
    for finding in findings:
        if finding["file_id"]:
            per_file[finding["file_id"]].append(finding)
    infected = sorted((f for f in files if per_file[f["id"]]),
                      key=lambda f: (-f["priority"], f["path"]))
    below = scan["health"]["settings"]["repository"]["attention_from"]
    unhealthy = sorted((f for f in files if not per_file[f["id"]] and f["health"] < below),
                       key=lambda f: (f["health"], f["path"]))
    return {
        "files": [
            {"rank": rank, "file_id": f["id"], "path": f["path"], "priority": f["priority"],
             "health": f["health"], "reason": _why_fix(f, per_file[f["id"]]),
             "findings": sorted(per_file[f["id"]],
                                key=lambda x: (SEVERITY_ORDER[x["severity"]], x["line"]))}
            for rank, f in enumerate(infected, 1)],
        "libraries": sorted((f for f in findings if f["library"]),
                            key=lambda f: (SEVERITY_ORDER[f["severity"]], f["library"])),
        "unhealthy_files": [
            {"file_id": f["id"], "path": f["path"], "health": f["health"],
             "reason": _why_unhealthy(scan, f)} for f in unhealthy[:UNHEALTHY_FILES]],
    }


def _why_fix(file: dict, findings: list[dict]) -> str:
    counts = Counter(f["severity"] for f in findings)
    parts = [f"{counts[s]} {s}" for s in SEVERITY_ORDER if counts[s]]
    text = f"{' and '.join(parts)} security finding{'s' if len(findings) > 1 else ''}"
    if file["reach"]:
        text += f"; {file['reach']} other file{'s' if file['reach'] > 1 else ''} could be affected"
    else:
        text += "; no other file was found to use it"
    if file["recent_risk"]:
        text += f"; average risk of its recent commits is {file['recent_risk']:.2f}"
    return text + "."


def _why_unhealthy(scan: dict, file: dict) -> str:
    weights = scan["health"]["settings"]["file_weights"]
    main = sorted(SIGNALS, key=lambda s: -weights[s] * file[s])[:2]
    return "; ".join(SIGNALS[s] for s in main if file[s]) + "."


def compare(new: dict, old: dict, new_files: list[dict], old_files: list[dict],
            new_findings: list[dict], old_findings: list[dict]) -> dict:
    """What changed between two scans of one repository."""
    cautions = []
    for column, name in (("model_version", "risk model"), ("formula_version", "health formula")):
        if new[column] != old[column]:
            cautions.append(f"The {name} changed between the scans, so the scores cannot be compared.")
    same_measure = not cautions
    for name, check in new["health"]["checks"].items():
        before = old["health"]["checks"][name]
        if (check["status"], check["version"]) != (before["status"], before["version"]):
            cautions.append(f"The {name} check did not run in the same way in both scans.")
            same_measure = False
    both = new["health_index"] is not None and old["health_index"] is not None

    def key(f):  # line numbers move when code is edited, so they are not used
        return f["tool"], f["path"], f["library"] or f["rule"]

    def minus(a, b):
        left, result = Counter(map(key, b)), []
        for finding in a:
            if left[key(finding)]:
                left[key(finding)] -= 1
            else:
                result.append(finding)
        return result

    before = {f["path"]: f["health"] for f in old_files}
    changed = [
        {"path": f["path"], "old_health": before[f["path"]], "new_health": f["health"],
         "change": round(f["health"] - before[f["path"]], 1)}
        for f in new_files if f["path"] in before and f["health"] != before[f["path"]]]
    return {
        "scan_id": new["id"], "old_scan_id": old["id"],
        "health_index": new["health_index"], "old_health_index": old["health_index"],
        "change": round(new["health_index"] - old["health_index"], 1)
        if both and same_measure else None,
        "cautions": cautions,
        "fixed_findings": minus(old_findings, new_findings),
        "new_findings": minus(new_findings, old_findings),
        "changed_files": sorted(changed, key=lambda f: (-abs(f["change"]), f["path"])),
    }
