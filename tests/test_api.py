"""Follow the whole path: link in, saved and scored commits out.

A small local repository stands in for GitHub, so the tests need no internet.
"""

import sqlite3
import subprocess
import threading

import pytest
from fastapi.testclient import TestClient

from gitpulse import scanner as scanner_module
from gitpulse.api import create_app
from gitpulse.database import Database
from gitpulse.features import measure_history
from gitpulse.reader import ReadError
from gitpulse.risk import RiskModel
from gitpulse.security import Check, Finding
from tests.test_features import lines, repo  # noqa: F401

LINK = "https://github.com/example/shop"


class App:
    def __init__(self, folder, source):
        self.source = source
        self.gate = threading.Event()  # lets a test hold a scan at the copying step
        self.gate.set()
        self.copies = []
        self.api = create_app(folder / "test.db", copy=self.copy)
        self.http = TestClient(self.api)

    def copy(self, url, target, stop):
        self.gate.wait(10)
        self.copies.append(target)
        if isinstance(self.source, Exception):
            raise self.source
        subprocess.run(["git", "clone", "-q", "--bare", self.source, str(target)], check=True)

    def scan(self, **body):
        scan_id = self.http.post("/api/scans", json={"url": LINK, **body}).json()["id"]
        self.api.state.scanner.wait(60)
        return self.http.get(f"/api/scans/{scan_id}").json()


@pytest.fixture
def checks(monkeypatch):
    """Stand-ins for the two scanners, so these tests are quick. test_security.py runs the real ones."""
    checks = {"code": Check("done", "1"), "libraries": Check("done", "1")}
    monkeypatch.setattr(scanner_module, "check_code", lambda *_: checks["code"])
    monkeypatch.setattr(scanner_module, "check_libraries", lambda *_: checks["libraries"])
    return checks


@pytest.fixture
def app(repo, checks, tmp_path_factory):
    app = App(tmp_path_factory.mktemp("data"), repo.path)
    with app.http:
        yield app


@pytest.fixture
def shop(repo):
    for day in range(6):
        repo.commit("Asha Rao", day, {f"src/{day % 2}.java": lines(5 + day * 60)}, f"change {day}")


def test_scan_saves_the_same_scores_as_the_model(app, shop, repo):
    scan = app.scan()
    assert (scan["status"], scan["error"], scan["warnings"]) == ("done", None, [])
    assert {s["status"] for s in scan["steps"]} == {"done"}
    assert scan["commits_in_history"] == sum(scan["levels"].values()) == 6
    assert scan["model_version"].startswith("readable-")

    page = app.http.get(f"/api/scans/{scan['id']}/commits").json()
    assert [c["subject"] for c in page["commits"]] == [f"change {d}" for d in range(5, -1, -1)]
    assert page["commits"][0]["sha"] == scan["version_scanned"]
    expected = {r["commit"]: r["risk"] for r in RiskModel().score_repository(repo.path)}
    assert {c["sha"]: c["risk"] for c in page["commits"]} == expected

    newest = app.http.get(f"/api/scans/{scan['id']}/commits/{scan['version_scanned']}").json()
    assert newest["author"] == "Asha Rao"
    assert len(newest["reasons"]) == 3
    assert newest["features"] == pytest.approx(measure_history(repo.path)[-1].features, abs=0.01)
    assert newest["files"] == [{"path": "src/1.java", "lines_added": 120, "lines_deleted": 0}]


def test_pages_filters_and_sorting(app, shop):
    url = f"/api/scans/{app.scan()['id']}/commits"
    everything = app.http.get(url).json()["commits"]
    second = app.http.get(url, params={"page": 2, "per_page": 4}).json()
    assert second["total"] == 6 and second["commits"] == everything[4:]
    by_risk = [c["risk"] for c in app.http.get(url, params={"sort": "risk"}).json()["commits"]]
    assert by_risk == sorted(by_risk, reverse=True)
    for level in ("low", "medium", "high"):
        found = app.http.get(url, params={"level": level}).json()
        assert found["commits"] == [c for c in everything if c["level"] == level]
        assert found["total"] == len(found["commits"])


def test_only_the_latest_commits_are_scored(app, shop, monkeypatch):
    monkeypatch.setattr(scanner_module, "LATEST_COMMITS", 2)
    scan = app.scan()
    assert scan["commits_in_history"] == 6
    assert sum(scan["levels"].values()) == 2


def test_progress_and_second_scan(app, shop):
    app.gate.clear()
    first = app.http.post("/api/scans", json={"url": LINK})
    assert first.status_code == 202
    second = app.http.post("/api/scans", json={"url": LINK})
    assert second.status_code == 409 and "still running" in second.json()["detail"]
    waiting = app.http.get(f"/api/scans/{first.json()['id']}").json()
    assert waiting["status"] in ("waiting", "running")
    assert [s["status"] for s in waiting["steps"]][1:] == ["waiting"] * 6
    app.gate.set()
    app.api.state.scanner.wait(60)
    assert app.scan()["status"] == "done"  # a finished scan no longer blocks


def test_copied_repository_is_deleted(app, shop):
    app.scan()
    assert not app.copies[0].exists()


def test_rescan_keeps_the_old_scan(app, shop, repo):
    old = app.scan()
    repo.commit("Ben", 9, {"src/new.java": lines(3)})
    new = app.scan()
    assert new["version_scanned"] != old["version_scanned"]
    assert app.http.get(f"/api/scans/{old['id']}").json() == old


def test_failed_scan_explains_itself(app):
    app.source = ReadError("GitHub has no public repository there")
    scan = app.scan()
    assert (scan["status"], scan["error"]) == ("failed", "GitHub has no public repository there")
    assert scan["steps"][0]["status"] == "failed"


def test_unexpected_error_hides_details_and_frees_the_app(app, shop, repo):
    app.source = RuntimeError("secret path")
    scan = app.scan()
    assert scan["status"] == "failed" and "secret" not in scan["error"]
    app.source = repo.path
    assert app.scan()["status"] == "done"


def test_empty_repository(app):
    scan = app.scan()
    assert scan["status"] == "failed" and "empty" in scan["error"]
    assert [s["status"] for s in scan["steps"]] == ["done", "failed"] + ["waiting"] * 5


def test_repository_without_java_gets_a_warning(app, repo):
    repo.commit("Asha", 0, {"main.py": lines(3)})
    assert "Java" in app.scan()["warnings"][0]


def test_bad_requests(app, shop):
    scan = app.scan()
    for body in ({"url": "https://evil.com/a/b"}, {}, {"url": LINK, "model": "other"}):
        answer = app.http.post("/api/scans", json=body)
        assert answer.status_code == 400 and isinstance(answer.json()["detail"], str)
    for path in ("999", "999/commits", f"{scan['id']}/commits/missing"):
        assert app.http.get(f"/api/scans/{path}").status_code == 404
    for path in ("x", str(10**30), f"{scan['id']}/commits?page=0"):
        assert app.http.get(f"/api/scans/{path}").status_code == 400


def test_scan_cut_off_by_a_crash_is_closed_at_the_next_start(repo, tmp_path_factory):
    folder = tmp_path_factory.mktemp("data")
    scan_id = Database(folder / "test.db").create_scan(LINK, "example", "shop", "readable")
    with App(folder, repo.path).http as http:
        scan = http.get(f"/api/scans/{scan_id}").json()
    assert scan["status"] == "failed" and "interrupted" in scan["error"]


def finding(path, severity, line=1, **more):
    return Finding("semgrep", "rule", severity, path, "problem", "fix", line, **more)


@pytest.fixture
def linked(repo, checks):
    """Page uses Cart, and Cart uses Price. Price has a problem."""
    for day, (name, text) in enumerate([("Price", ""), ("Cart", "Price p;"), ("Page", "Cart c;")]):
        repo.commit("Asha", day, {f"src/shop/{name}.java": f"package shop;\nclass {name} {{ {text} }}\n"})
    checks["code"].findings = [finding("src/shop/Price.java", "high")]
    checks["libraries"].findings = [
        Finding("osv-scanner", "GHSA-1", "high", "pom.xml", "problem", "fix", library="x:y 1.0")]


def test_health_report(app, linked):
    scan = app.scan()
    report = app.http.get(f"/api/scans/{scan['id']}/report").json()
    assert scan["health_index"] == report["health_index"]
    assert report["status"] == "unwell"
    assert report["states"] == {"infected": 1, "exposed": 2, "unwell": 0, "fine": 0}
    assert (report["findings"]["high"], report["libraries"]["high"], report["library_points"]) == (1, 1, 5)
    assert report["average"] + sum(p["points"] for p in report["lost_points"]) == pytest.approx(100, abs=0.3)
    # The high finding in Price limits the index to 59.
    assert report["health_index"] == pytest.approx(
        min(59, 0.7 * report["average"] + 0.3 * report["worst"] - 5), abs=0.1)


def test_map_and_file(app, linked):
    url = f"/api/scans/{app.scan()['id']}"
    body = app.http.get(f"{url}/map").json()
    names = {f["id"]: f["path"][9:-5] for f in body["files"]}
    assert list(names.values()) == ["Price", "Cart", "Page"]  # most important first
    assert {(names[k["from_file_id"]], names[k["to_file_id"]]) for k in body["links"]} == {
        ("Cart", "Price"), ("Page", "Cart")}
    assert [(p["name"], p["files"], p["infected"]) for p in body["packages"]] == [("shop", 3, 1)]
    assert app.http.get(f"{url}/map", params={"package": "none"}).json()["files"] == []

    price = app.http.get(f"{url}/files/{body['files'][0]['id']}").json()
    assert (price["health"], price["reach"], price["exposure"]) == (40, 2, 0.6)
    assert [f["path"] for f in price["used_by_files"]] == ["src/shop/Cart.java"] and price["uses"] == []
    assert len(price["findings"]) == len(price["commits"]) == 1
    assert price["signals"][1]["value"] == pytest.approx(
        price["commits"][0]["risk"], abs=1e-3)
    assert app.http.get(f"{url}/files/999999").status_code == 404


def test_treatment_order(app, linked, checks):
    checks["code"].findings.append(finding("src/shop/Page.java", "low"))
    plan = app.http.get(f"/api/scans/{app.scan()['id']}/treatment").json()
    assert [(f["rank"], f["path"]) for f in plan["files"]] == [
        (1, "src/shop/Price.java"), (2, "src/shop/Page.java")]
    assert "1 high security finding; 2 other files" in plan["files"][0]["reason"]
    assert [x["library"] for x in plan["libraries"]] == ["x:y 1.0"]


def test_rescan_shows_what_changed(app, linked, checks):
    old = app.scan()
    checks["code"].findings = []
    new = app.scan()
    change = app.http.get(f"/api/scans/{new['id']}/compare/{old['id']}").json()
    assert change["change"] == pytest.approx(new["health_index"] - old["health_index"], abs=0.05) and change["change"] > 0
    assert [f["path"] for f in change["fixed_findings"]] == ["src/shop/Price.java"]
    assert change["new_findings"] == change["cautions"] == []
    assert [f["path"] for f in change["changed_files"]] == ["src/shop/Price.java"]

    checks["code"].status = "failed"
    broken = app.scan()
    change = app.http.get(f"/api/scans/{broken['id']}/compare/{new['id']}").json()
    assert change["change"] is None and change["cautions"]


def test_missing_scanner_keeps_the_report_but_not_the_verdict(app, linked, checks):
    checks["code"] = Check("failed", note="The code check did not finish: broken")
    scan = app.scan()
    report = app.http.get(f"/api/scans/{scan['id']}/report").json()
    assert (scan["status"], report["status"]) == ("done", "incomplete")
    assert "broken" in report["warnings"][0] and "may be lower" in report["warnings"][1]


def test_report_without_java_or_without_a_finished_scan(app, repo):
    repo.commit("Asha", 0, {"main.py": lines(3)})
    scan = app.scan()
    report = app.http.get(f"/api/scans/{scan['id']}/report").json()
    assert (report["health_index"], report["status"], report["files"]) == (None, "not calculated", 0)
    app.source = ReadError("no")
    failed = app.scan()
    for page in ("report", "map", "treatment", "files/1", f"compare/{scan['id']}"):
        assert app.http.get(f"/api/scans/{failed['id']}/{page}").status_code == 409
        assert app.http.get(f"/api/scans/999/{page}").status_code == 404


def test_a_database_from_the_first_version_still_opens(tmp_path):
    path = tmp_path / "old.db"
    Database(path)
    with sqlite3.connect(path) as db:
        for column in ("health_index", "formula_version", "health"):
            db.execute(f"ALTER TABLE scans DROP COLUMN {column}")
    database = Database(path)
    scan_id = database.create_scan(LINK, "example", "shop", "readable")
    assert database.get_scan(scan_id)["health"] is None
