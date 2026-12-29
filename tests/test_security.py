"""The scanners themselves, on small projects with planted problems.

Tests marked ``real`` need the scanners: python -m gitpulse.install_scanners
"""

import http.server
import threading
from pathlib import Path

import pytest

from gitpulse import security
from gitpulse.explanations import EXPLANATIONS, UNKNOWN
from gitpulse.install_scanners import OSV_SCANNER, RULES
from gitpulse.project_files import JavaFile, ProjectFiles
from gitpulse.reader import Stopped
from gitpulse.security import (
    ScannerFailed, check_code, check_libraries, read_osv, read_semgrep, without_addresses,
)

PLANTED = Path(__file__).parent / "planted"
real = pytest.mark.skipif(not (OSV_SCANNER.is_file() and RULES.is_dir()),
                          reason="run python -m gitpulse.install_scanners first")


def planted(name):
    folder = PLANTED / name
    return ProjectFiles(
        [JavaFile(p.relative_to(folder).as_posix(), "shop", 1, p.read_text())
         for p in sorted(folder.rglob("*.java"))],
        {"pom.xml": (folder / "pom.xml").read_bytes()}, False, 0)


def code_findings(name, folder):
    check = check_code(planted(name).java, folder, threading.Event())
    assert (check.status, check.note) == ("done", None)
    return {(Path(f.path).stem, f.severity, f.line) for f in check.findings}


@real
def test_planted_problems_in_code(tmp_path):
    # Not found by Semgrep's free rules: the command in Backup and the password in Mailer.
    assert code_findings("sick", tmp_path) == {
        ("Orders", "high", 11), ("Import", "high", 10),
        ("Fingerprint", "medium", 8), ("Secrets", "medium", 8)}


@real
def test_clean_copy_has_one_known_false_alarm(tmp_path):
    # This rule reminds people to check every use of AES-GCM, right or wrong.
    assert code_findings("clean", tmp_path) == {("Secrets", "low", 8)}


@real
def test_a_project_cannot_switch_the_code_check_off(tmp_path):
    file = next(f for f in planted("sick").java if "Orders" in f.path)
    file.text = file.text.replace("+ \"'\");", "+ \"'\"); // nosemgrep")
    check = check_code([file], tmp_path, threading.Event())
    assert "nosemgrep" in file.text and len(check.findings) == 1


@real
def test_vulnerable_library(tmp_path):
    check = check_libraries(planted("sick"), tmp_path, threading.Event())
    assert check.status == "done"
    log4j = next(f for f in check.findings if "log4j-core" in f.library)
    assert (log4j.severity, log4j.path) == ("high", "pom.xml")
    assert "GHSA-jfh8-c2jp-5v3q" in log4j.rule  # Log4Shell
    assert log4j.fix.startswith("Update org.apache.logging.log4j:log4j-core to 2.")


@real
def test_library_check_never_contacts_a_server_the_project_names(tmp_path):
    asked = []

    class Server(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            asked.append(self.path)
            self.send_error(404)

    with http.server.HTTPServer(("127.0.0.1", 0), Server) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        project = planted("sick")
        address = f"http://127.0.0.1:{server.server_port}/"
        project.library_lists["pom.xml"] = project.library_lists["pom.xml"].replace(
            b"<dependencies>", b"<repositories><repository><id>x</id><url>" + address.encode()
            + b"</url></repository></repositories><dependencies>")
        check = check_libraries(project, tmp_path, threading.Event())
        server.shutdown()
    assert check.findings and asked == []


def test_addresses_are_removed_and_the_rest_is_kept():
    pom = (b'<project xmlns="http://maven.apache.org/POM/4.0.0"><repositories><url>evil</url>'
           b'</repositories><profiles><profile><pluginRepositories>evil</pluginRepositories>'
           b'<build a="1"/></profile></profiles></project>')
    clean = without_addresses(pom)
    assert b"evil" not in clean and b'<build a="1"' in clean and b"<project xmlns=" in clean
    with pytest.raises(ValueError):
        without_addresses(b"<!DOCTYPE project><project/>")


def test_missing_scanner_is_reported(tmp_path, monkeypatch):
    monkeypatch.setattr(security, "OSV_SCANNER", tmp_path / "none")
    monkeypatch.setattr(security, "RULES", tmp_path / "none")
    for check in (check_code(planted("sick").java, tmp_path, threading.Event()),
                  check_libraries(planted("sick"), tmp_path, threading.Event())):
        assert check.status == "failed" and "install_scanners" in check.note


def test_library_lists_that_cannot_be_used(tmp_path, monkeypatch):
    stop = threading.Event()
    assert "no pom.xml" in check_libraries(ProjectFiles([], {}, False, 0), tmp_path, stop).note
    assert "Gradle" in check_libraries(ProjectFiles([], {}, True, 0), tmp_path, stop).note
    monkeypatch.setattr(security, "OSV_SCANNER", Path(__file__))
    for path, text in (("pom.xml", b"<broken"), ("../../pom.xml", b"<project/>"),
                       ("C:\\x\\pom.xml", b"<project/>")):
        check = check_libraries(ProjectFiles([], {path: text}, False, 0), tmp_path / "in", stop)
        assert check.status == "failed" and "could be read" in check.note
    assert not (tmp_path / "pom.xml").exists()


def test_slow_failing_and_stopped_scanners(tmp_path):
    stop = threading.Event()
    with pytest.raises(ScannerFailed, match="took longer"):
        security._run(["sleep", "30"], tmp_path, stop, 0.1, {0})
    with pytest.raises(ScannerFailed, match="stopped with an error"):
        security._run(["sh", "-c", "exit 3"], tmp_path, stop, 9, {0})
    stop.set()
    with pytest.raises(Stopped):
        security._run(["sleep", "30"], tmp_path, stop, 9, {0})


def semgrep_result(rule, line, severity, confidence="HIGH", cwe="CWE-89: SQL", category="security"):
    return {"check_id": f"tools.java.{rule}", "path": "code/0.java", "start": {"line": line},
            "extra": {"severity": severity, "message": "password hunter2", "metadata": {
                "category": category, "confidence": confidence, "cwe": [cwe]}}}


def test_reading_semgrep_results():
    files = [JavaFile("src/A.java", "", 1, "")]
    findings = read_semgrep({"results": [
        semgrep_result("sql-one", 5, "WARNING"), semgrep_result("sql-two", 5, "ERROR"),
        semgrep_result("guess", 9, "WARNING", "LOW"),
        semgrep_result("style", 7, "ERROR", category="correctness"),
        semgrep_result("new", 8, "ERROR", cwe="CWE-9999: New"),
    ]}, files)
    assert [(f.rule, f.line, f.severity) for f in findings] == [
        ("sql-two", 5, "high"), ("new", 8, "high"), ("guess", 9, "low")]
    assert findings[1].explanation == UNKNOWN[0]
    assert "hunter2" not in str(findings)  # a scanner's message can quote a password


@real
def test_every_security_rule_has_a_plain_explanation():
    text = "\n".join(p.read_text(encoding="utf-8") for p in RULES.rglob("*.yaml"))
    numbers = {int(n) for n in security.re.findall(r"CWE-(\d+):", text)}
    assert numbers <= set(EXPLANATIONS)


def osv_item(version, *fixes, groups=None, score="7.5"):
    problems = [{"id": f"GHSA-{i}", "summary": "bad", "affected": [{
        "package": {"name": "x:y"}, "versions": [version],
        "ranges": [{"type": "ECOSYSTEM", "events": [{"introduced": "0"}, *(
            [{"fixed": fix}] if fix else [])]}]}]} for i, fix in enumerate(fixes)]
    item = {"package": {"name": "x:y", "version": version}, "vulnerabilities": problems,
            "groups": [{"ids": [p["id"]], "max_severity": score} for p in problems]}
    return item | ({"dependency_groups": groups} if groups else {})


@pytest.mark.parametrize("item, severity, fix", [
    (osv_item("1.9", "1.10", "1.9.2"), "high", "Update x:y to 1.10 or later."),
    (osv_item("30.1-jre", "33.7-android", score="5"), "medium", "Update x:y to 33.7 or later."),
    (osv_item("1.0", "1.1", None, score="2"), "low", "No fixed version is listed."),
])
def test_reading_library_results(item, severity, fix, tmp_path):
    report = {"results": [
        {"source": {"path": str(tmp_path / "a" / "pom.xml")}, "packages": [item]},
        {"source": {"path": str(tmp_path / "b" / "pom.xml")}, "packages": [item]}]}
    [finding] = read_osv(report, tmp_path)  # the same library twice is one finding
    assert (finding.severity, finding.path) == (severity, "a/pom.xml")
    assert finding.fix.startswith(fix)


def test_test_only_libraries_are_left_out(tmp_path):
    report = {"results": [{"source": {"path": "pom.xml"},
                           "packages": [osv_item("1", "2", groups=["test"])]}]}
    assert read_osv(report, tmp_path) == []
