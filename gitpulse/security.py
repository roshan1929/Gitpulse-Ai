"""Run the two security scanners and turn their reports into findings.

Semgrep looks for risky patterns in the Java code. OSV-Scanner compares the
project's libraries with a public list of known vulnerabilities.

The scanned project is a stranger's, so the scanners never see the project itself:
- only its Java files and library lists are copied, the Java files under plain
  numbers, so odd file names can do no harm;
- settings and notes inside the project cannot switch a check off;
- library lists lose their own download addresses, so a project cannot make the
  scanner contact a server of its choice.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import xml.etree.ElementTree as ElementTree
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from gitpulse.explanations import explain
from gitpulse.install_scanners import OSV_SCANNER, RULES, VULNERABILITIES, rules_version
from gitpulse.project_files import JavaFile, ProjectFiles
from gitpulse.reader import INTERRUPTED, Stopped, _kill

CODE_SECONDS = 240
LIBRARY_SECONDS = 120
SEVERITIES = ("low", "medium", "high")
SEMGREP_LEVELS = {"INFO": "low", "LOW": "low", "WARNING": "medium", "MEDIUM": "medium",
                  "ERROR": "high", "HIGH": "high", "CRITICAL": "high"}
ElementTree.register_namespace("", "http://maven.apache.org/POM/4.0.0")  # keep pom.xml readable
NOT_INSTALLED = "not installed. Run: python -m gitpulse.install_scanners"


class ScannerFailed(RuntimeError):
    """The message completes the sentence "The code check did not finish: ..."."""


@dataclass
class Finding:
    tool: str                       # "semgrep" or "osv-scanner"
    rule: str                       # the rule, or the ids of the known vulnerabilities
    severity: str                   # "low", "medium" or "high"
    path: str                       # the Java file, or the list that names the library
    explanation: str
    fix: str
    line: int | None = None
    library: str | None = None
    link: str | None = None


@dataclass
class Check:
    """What one scanner did. ``status`` is done, partial, failed or skipped."""
    status: str
    version: str | None = None
    note: str | None = None
    findings: list[Finding] = field(default_factory=list)


def check_code(files: list[JavaFile], folder: Path, stop: threading.Event) -> Check:
    if not files:
        return Check("skipped", note="There are no Java files to check.")
    program = _semgrep()
    try:
        if program is None or not RULES.is_dir():
            raise ScannerFailed(NOT_INSTALLED)
        code = folder / "code"
        code.mkdir()
        for number, file in enumerate(files):
            (code / f"{number}.java").write_text(file.text, encoding="utf-8")
        output, _ = _run(
            [program, "scan", "--json", "--quiet", "--metrics=off", "--disable-version-check",
             "--no-git-ignore", "--disable-nosem", "--x-ignore-semgrepignore-files",
             "--config", str(RULES), str(code)],
            folder, stop, CODE_SECONDS, good_codes={0})
        report = _read_json(output)
    except ScannerFailed as error:
        return Check("failed", note=f"The code check did not finish: {error}")
    unread = {e["path"] for e in report["errors"] if e.get("path")}
    check = Check("done", f"semgrep {report['version']}, rules {rules_version()}",
                  findings=read_semgrep(report, files))
    if unread:
        check.status = "partial"
        check.note = f"{len(unread)} Java file(s) could only be checked in part."
    return check


def _semgrep() -> str | None:
    """Prefer the copy installed next to this Python over any other on the computer."""
    return shutil.which("semgrep", path=str(Path(sys.executable).parent)) or shutil.which("semgrep")


def read_semgrep(report: dict, files: list[JavaFile]) -> list[Finding]:
    found: dict[tuple, Finding] = {}
    for result in report["results"]:
        about = result["extra"].get("metadata", {})
        if about.get("category") != "security":
            continue  # some rules are about style or correctness
        severity = SEMGREP_LEVELS.get(result["extra"]["severity"], "medium")
        if about.get("confidence") == "LOW":  # Semgrep's own mark for "often a false alarm"
            severity = SEVERITIES[max(0, SEVERITIES.index(severity) - 1)]
        cwe = _cwe_number(about.get("cwe"))
        problem, fix = explain(cwe)
        # The scanner's message and code lines can contain a password, so they are not kept.
        finding = Finding(
            "semgrep", result["check_id"].rpartition(".")[2], severity,
            files[int(PurePosixPath(result["path"].replace("\\", "/")).stem)].path,
            problem, fix, result["start"]["line"],
            link=f"https://cwe.mitre.org/data/definitions/{cwe}.html" if cwe else None)
        # Several rules can report one problem. Count it once, with the highest severity.
        key = (finding.path, finding.line, problem)
        if key not in found or _worse(severity, found[key].severity):
            found[key] = finding
    return sorted(found.values(), key=lambda f: (f.path, f.line))


def _cwe_number(value) -> int | None:
    first = value[0] if isinstance(value, list) and value else value
    match = re.match(r"CWE-(\d+)", first or "")
    return int(match[1]) if match else None


def _worse(a: str, b: str) -> bool:
    return SEVERITIES.index(a) > SEVERITIES.index(b)


def check_libraries(project: ProjectFiles, folder: Path, stop: threading.Event) -> Check:
    if not project.library_lists:
        if project.has_gradle_build:
            return Check("skipped", note="Libraries were not checked: this project uses Gradle "
                         "without a gradle.lockfile, so its exact library versions are not listed.")
        return Check("skipped", note="Libraries were not checked: there is no pom.xml or "
                     "gradle.lockfile that lists them.")
    try:
        if not OSV_SCANNER.is_file():
            raise ScannerFailed(NOT_INSTALLED)
        copy = folder / "libraries"
        unread = 0
        for path, content in project.library_lists.items():
            try:
                if not _is_safe_path(path):
                    raise ValueError(path)
                if path.endswith(".xml"):
                    content = without_addresses(content)
            except (ValueError, LookupError, ElementTree.ParseError):
                unread += 1
                continue
            target = copy / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
        if unread == len(project.library_lists):
            raise ScannerFailed("no library list could be read")
        check = _run_osv(copy, folder, stop)
    except ScannerFailed as error:
        return Check("failed", note=f"The library check did not finish: {error}")
    if unread:
        check.status = "partial"
        check.note = " ".join(filter(None, [
            check.note, f"{unread} library list(s) could not be read and were left out."]))
    return check


def _run_osv(copy: Path, folder: Path, stop: threading.Event) -> Check:
    settings = folder / "osv-settings.toml"
    settings.write_text("")  # used in place of any settings from the project
    VULNERABILITIES.mkdir(parents=True, exist_ok=True)
    command = [str(OSV_SCANNER), "scan", "source", "--recursive", "--no-ignore", "--format", "json",
               "--config", str(settings), "--offline-vulnerabilities", "--data-source", "native"]
    environment = {"OSV_SCANNER_LOCAL_DB_CACHE_DIRECTORY": str(VULNERABILITIES)}
    status, note = "done", None
    # 0 means nothing found, 1 something found, 128 no libraries in the lists.
    output, code = _run([*command, "--download-offline-databases", str(copy)],
                        folder, stop, LIBRARY_SECONDS, {0, 1, 127, 128}, environment)
    if code == 127:  # usually: some library's own library list could not be found
        output, code = _run([*command, "--no-resolve", str(copy)],
                            folder, stop, LIBRARY_SECONDS, {0, 1, 128}, environment)
        status = "partial"
        note = ("Only the libraries that the project names itself, with a version, were checked. "
                "The libraries those bring along could not be worked out.")
    findings = read_osv(_read_json(output), copy) if code != 128 else []
    return Check(status, OSV_SCANNER.parent.name, note, findings)


def _is_safe_path(path: str) -> bool:
    """Only copy lists whose path stays inside the folder on every system."""
    return len(path) < 200 and all(
        re.fullmatch(r"[\w. ()+@-]+", part) and part.strip(". ") for part in path.split("/"))


def without_addresses(pom: bytes) -> bytes:
    """Remove the <repositories> parts of a pom.xml, which name servers to download from."""
    if b"<!DOCTYPE" in pom or b"<!ENTITY" in pom:  # never needed here, and can hide things
        raise ValueError("a DOCTYPE is not accepted")
    root = ElementTree.fromstring(pom)
    for parent in list(root.iter()):
        for child in list(parent):
            name = str(child.tag).rpartition("}")[2].lower()
            if name in {"repositories", "pluginrepositories"}:
                parent.remove(child)
    return ElementTree.tostring(root, encoding="utf-8", xml_declaration=True)


def read_osv(report: dict, copy: Path) -> list[Finding]:
    """One finding per vulnerable library version, however many problems it has."""
    found: dict[str, Finding] = {}
    for source in report.get("results") or []:
        path = _relative(source["source"]["path"], copy)
        for item in source["packages"]:
            groups = item.get("dependency_groups")
            if groups and set(groups) == {"test"}:
                continue  # only used by the project's own tests
            package, problems = item["package"], item.get("vulnerabilities") or []
            library = f"{package['name']} {package['version']}"
            if not problems or library in found:
                continue
            ids = sorted(p["id"] for p in problems)
            severity = _library_severity(item, problems)
            fixed = _fixed_version(package, problems)
            count = "1 known vulnerability" if len(ids) == 1 else f"{len(ids)} known vulnerabilities"
            worst = max(problems, key=lambda p: _score(item, p["id"]))
            found[library] = Finding(
                "osv-scanner", ", ".join(ids), severity, path,
                f"This library version has {count}. "
                f"The most serious: {worst.get('summary') or worst['id']}",
                f"Update {package['name']} to {fixed} or later." if fixed else
                "No fixed version is listed. Look for a newer major version or another library.",
                library=library, link=f"https://osv.dev/vulnerability/{worst['id']}")
    return sorted(found.values(), key=lambda f: (-SEVERITIES.index(f.severity), f.library))


def _relative(path: str, copy: Path) -> str:
    try:
        return Path(path).resolve().relative_to(copy.resolve()).as_posix()
    except ValueError:
        return PurePosixPath(path.replace("\\", "/")).name


def _score(item: dict, vulnerability: str) -> float:
    for group in item.get("groups") or []:
        if vulnerability in group["ids"]:
            try:
                return float(group.get("max_severity") or 0)
            except ValueError:
                return 0
    return 0


def _library_severity(item: dict, problems: list[dict]) -> str:
    """CVSS, the usual 0 to 10 scale, calls 7 and above high and below 4 low."""
    highest = max(_score(item, p["id"]) for p in problems)
    if highest:
        return "high" if highest >= 7 else "medium" if highest >= 4 else "low"
    words = {str((p.get("database_specific") or {}).get("severity")).upper() for p in problems}
    return "high" if words & {"HIGH", "CRITICAL"} else "medium"


def _fixed_version(package: dict, problems: list[dict]) -> str | None:
    """The lowest version that fixes every problem, or None if one has no fix."""
    needed = []
    for problem in problems:
        fixes = [event["fixed"]
                 for affected in problem.get("affected", [])
                 if affected.get("package", {}).get("name") == package["name"]
                 and package["version"] in affected.get("versions", [])
                 for part in affected.get("ranges", []) if part["type"] == "ECOSYSTEM"
                 for event in part["events"] if "fixed" in event]
        later = [v for v in fixes if _version_key(v) > _version_key(package["version"])]
        if not later:
            return None
        needed.append(min(later, key=_version_key))
    version = max(needed, key=_version_key)
    # "33.7-android" also means "33.7-jre" is fixed, so leave out an ending that is not ours.
    ending = version.partition("-")[2]
    return version if package["version"].endswith(ending) else version.partition("-")[0]


def _version_key(version: str) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", version))


def _run(command: list[str], folder: Path, stop: threading.Event, max_seconds: float,
         good_codes: set[int], environment: dict[str, str] | None = None) -> tuple[bytes, int]:
    """Run a scanner without a shell. Stop it when it is slow or the program closes."""
    try:
        process = subprocess.Popen(
            command, cwd=folder, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE, start_new_session=True,
            env={**os.environ, "PYTHONUTF8": "1", **(environment or {})})
    except OSError:
        raise ScannerFailed("the scanner could not be started") from None
    deadline = time.monotonic() + max_seconds
    try:
        while True:
            try:
                output, errors = process.communicate(timeout=0.5)
                break
            except subprocess.TimeoutExpired:
                if stop.is_set():
                    raise Stopped(INTERRUPTED) from None
                if time.monotonic() > deadline:
                    raise ScannerFailed(f"it took longer than {max_seconds / 60:.0f} minutes") from None
    finally:
        if process.poll() is None:
            _kill(process)
    if process.returncode not in good_codes:
        last_line = (errors.decode("utf-8", "replace").strip().splitlines() or [""])[-1]
        raise ScannerFailed(f"the scanner stopped with an error. {last_line[:200]}".strip())
    return output, process.returncode


def _read_json(output: bytes) -> dict:
    try:
        return json.loads(output)
    except ValueError:
        raise ScannerFailed("the scanner's report could not be read") from None
