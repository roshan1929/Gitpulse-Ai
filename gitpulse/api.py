"""The web addresses the dashboard calls. Start the server with: python -m gitpulse"""

from __future__ import annotations

import os
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Literal

from fastapi import FastAPI, HTTPException, Path as PathValue, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import BaseModel, Field

from gitpulse import reports
from gitpulse.database import Database, ScanAlreadyRunning
from gitpulse.reader import INTERRUPTED, copy_repository, parse_link
from gitpulse.scanner import MODELS, STEPS, Copy, Scanner

DEFAULT_DATABASE = Path(__file__).resolve().parent.parent / "var" / "gitpulse.db"

ModelName = Literal["readable", "codebert"]
Level = Literal["low", "medium", "high"]
ScanId = Annotated[int, PathValue(ge=1, le=2**63 - 1)]  # the largest number SQLite can hold


class NewScan(BaseModel):
    url: str = Field(examples=["https://github.com/apache/commons-csv"])
    model: ModelName | None = Field(None, description="Leave out to use the default model")


class ScanCreated(BaseModel):
    id: int


class Step(BaseModel):
    name: str
    label: str
    status: Literal["waiting", "running", "done", "failed"]


class Scan(BaseModel):
    id: int
    url: str
    owner: str
    name: str
    status: Literal["waiting", "running", "done", "failed"]
    steps: list[Step]
    error: str | None
    warnings: list[str]
    model: ModelName
    model_version: str | None
    version_scanned: str | None
    commits_in_history: int | None = Field(description="Every commit, merges included")
    health_index: float | None
    levels: dict[Level, int] = Field(description="How many scored commits have each risk level")
    created_at: str
    started_at: str | None
    finished_at: str | None


class Reason(BaseModel):
    feature: str
    label: str
    effect: Literal["raises risk", "lowers risk"]
    strength: float
    text: str


class Commit(BaseModel):
    sha: str
    author: str
    date: str
    subject: str
    risk: float = Field(description="0 to 1. Use it to rank commits, not as an exact chance")
    level: Level
    reasons: list[Reason]
    cautions: list[str]


class CommitPage(BaseModel):
    total: int
    page: int
    per_page: int
    commits: list[Commit]


class ChangedFile(BaseModel):
    path: str
    lines_added: int
    lines_deleted: int


class CommitDetail(Commit):
    features: dict[str, float]
    files: list[ChangedFile]


Severity = Literal["low", "medium", "high"]
FileState = Literal["infected", "exposed", "unwell", "fine"]
Health = Annotated[float, Field(ge=0, le=100, description="0 to 100, higher is healthier")]


class LostPoints(BaseModel):
    signal: str
    label: str
    points: float


class SecurityCheck(BaseModel):
    status: Literal["done", "partial", "failed", "skipped"]
    version: str | None
    note: str | None


class Report(BaseModel):
    scan_id: int
    health_index: Health | None
    status: Literal["healthy", "needs attention", "unwell", "incomplete", "not calculated"]
    average: float | None = Field(description="Average file health; widely used files count more")
    worst: float | None = Field(description="Average health of the least healthy tenth of files")
    library_points: float | None = Field(description="Points taken off for vulnerable libraries")
    lost_points: list[LostPoints] = Field(description="Why the average is below 100")
    checks: dict[Literal["code", "libraries"], SecurityCheck]
    files: int
    states: dict[FileState, int]
    findings: dict[Severity, int] = Field(description="Findings in the project's own code")
    libraries: dict[Severity, int] = Field(description="Vulnerable libraries")
    commits: dict[Level, int]
    warnings: list[str]
    model_version: str
    formula_version: str


class File(BaseModel):
    id: int
    path: str
    package: str
    lines: int
    health: Health
    state: FileState
    exposure: float
    used_by: int = Field(description="Files that use it directly")
    reach: int = Field(description="Files a problem here could affect, up to three steps away")
    priority: float


class Link(BaseModel):
    from_file_id: int = Field(description="This file uses the other one, so harm travels back to it")
    to_file_id: int


class Package(BaseModel):
    name: str
    files: int
    average_health: float
    lowest_health: float
    infected: int


class BodyMap(BaseModel):
    total_files: int
    files: list[File]
    links: list[Link]
    packages: list[Package]


class Finding(BaseModel):
    id: int
    file_id: int | None
    tool: str
    rule: str
    severity: Severity
    path: str
    line: int | None
    library: str | None
    explanation: str
    fix: str
    link: str | None


class Signal(BaseModel):
    signal: str
    label: str
    value: float
    weight: float
    points_lost: float


class FileName(BaseModel):
    id: int
    path: str
    state: FileState


class FileCommit(BaseModel):
    sha: str
    author: str
    date: str
    subject: str
    risk: float
    level: Level


class Diagnosis(File):
    signals: list[Signal]
    findings: list[Finding]
    uses: list[FileName]
    used_by_files: list[FileName]
    commits: list[FileCommit]


class FileTreatment(BaseModel):
    rank: int
    file_id: int
    path: str
    priority: float
    health: Health
    reason: str
    findings: list[Finding]


class UnhealthyFile(BaseModel):
    file_id: int
    path: str
    health: Health
    reason: str


class Treatment(BaseModel):
    files: list[FileTreatment]
    libraries: list[Finding]
    unhealthy_files: list[UnhealthyFile]


class ChangedHealth(BaseModel):
    path: str
    old_health: float
    new_health: float
    change: float


class Comparison(BaseModel):
    scan_id: int
    old_scan_id: int
    health_index: float | None
    old_health_index: float | None
    change: float | None = Field(description="Empty when the two scans were not measured alike")
    cautions: list[str]
    fixed_findings: list[Finding]
    new_findings: list[Finding]
    changed_files: list[ChangedHealth]


class Problem(BaseModel):
    detail: str


def _steps(scan: dict) -> list[dict]:
    """Turn the one saved step into a status for every step."""
    names = list(STEPS)
    if scan["status"] == "done":
        current = len(names)
    else:
        current = names.index(scan["step"]) if scan["step"] else 0
    return [
        {"name": name, "label": STEPS[name],
         "status": "done" if i < current else scan["status"] if i == current else "waiting"}
        for i, name in enumerate(names)
    ]


def create_app(database_path: Path | None = None, copy: Copy = copy_repository) -> FastAPI:
    default_model = os.environ.get("GITPULSE_MODEL", "readable")
    if default_model not in MODELS:
        raise ValueError(f"GITPULSE_MODEL must be one of: {', '.join(MODELS)}")
    database = Database(
        database_path or Path(os.environ.get("GITPULSE_DATABASE", DEFAULT_DATABASE)))
    scanner = Scanner(database, copy)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        database.fail_unfinished_scans(INTERRUPTED)  # left over if the program crashed
        yield
        scanner.close()

    app = FastAPI(title="GitPulse AI", version="0.2.0", lifespan=lifespan)
    app.state.scanner = scanner

    @app.exception_handler(RequestValidationError)
    async def explain_bad_input(request: Request, error: RequestValidationError):
        first = error.errors()[0]
        where = ".".join(str(p) for p in first["loc"][1:]) or "request"
        return JSONResponse({"detail": f"{where}: {first['msg']}"}, status_code=400)

    def find_scan(scan_id: int) -> dict:
        scan = database.get_scan(scan_id)
        if scan is None:
            raise HTTPException(404, f"There is no scan number {scan_id}.")
        return scan

    @app.get("/", include_in_schema=False)
    def home():
        return RedirectResponse("/docs")

    @app.post("/api/scans", status_code=202, response_model=ScanCreated,
              responses={400: {"model": Problem}, 409: {"model": Problem}})
    def start_scan(body: NewScan):
        """Start a scan. Returns at once; ask for the scan to follow its progress."""
        try:
            link = parse_link(body.url)
        except ValueError as error:
            raise HTTPException(400, str(error)) from None
        try:
            return {"id": scanner.start(link, body.model or default_model)}
        except ScanAlreadyRunning:
            raise HTTPException(
                409, "Another scan is still running. Wait for it to finish.") from None

    @app.get("/api/scans/{scan_id}", response_model=Scan, responses={404: {"model": Problem}})
    def get_scan(scan_id: ScanId):
        """Status, progress and totals of one scan."""
        scan = find_scan(scan_id)
        return {**scan, "steps": _steps(scan)}

    @app.get("/api/scans/{scan_id}/commits", response_model=CommitPage,
             responses={404: {"model": Problem}})
    def list_commits(
        scan_id: ScanId,
        level: Level | None = None,
        sort: Literal["newest", "risk"] = "newest",
        page: Annotated[int, Query(ge=1, le=1_000_000)] = 1,
        per_page: Annotated[int, Query(ge=1, le=200)] = 50,
    ):
        """Scored commits, one page at a time. Empty until the scan is done."""
        find_scan(scan_id)
        total, commits = database.list_commits(
            scan_id, level=level, sort=sort, page=page, per_page=per_page)
        return {"total": total, "page": page, "per_page": per_page, "commits": commits}

    @app.get("/api/scans/{scan_id}/commits/{sha}", response_model=CommitDetail,
             responses={404: {"model": Problem}})
    def get_commit(scan_id: ScanId, sha: str):
        """One commit with its reasons, model inputs and changed files."""
        find_scan(scan_id)
        commit = database.get_commit(scan_id, sha)
        if commit is None:
            raise HTTPException(404, "That commit was not scored in this scan.")
        return commit

    def find_report(scan_id: int) -> dict:
        scan = find_scan(scan_id)
        if scan["health"] is None:
            raise HTTPException(409, "This scan has no health report. "
                                "It is not finished, it failed, or an older version made it.")
        return scan

    no_report = {404: {"model": Problem}, 409: {"model": Problem}}

    @app.get("/api/scans/{scan_id}/report", response_model=Report, responses=no_report)
    def get_report(scan_id: ScanId):
        """The Health Index, where points were lost, and totals."""
        scan = find_report(scan_id)
        return reports.report(scan, database.list_files(scan_id), database.list_findings(scan_id))

    @app.get("/api/scans/{scan_id}/map", response_model=BodyMap, responses=no_report)
    def get_map(scan_id: ScanId, package: str | None = None):
        """The 60 most important files and their links, of the whole project or one package."""
        find_report(scan_id)
        return reports.body_map(
            database.list_files(scan_id), database.list_links(scan_id), package)

    @app.get("/api/scans/{scan_id}/files/{file_id}", response_model=Diagnosis,
             responses=no_report)
    def get_file(scan_id: ScanId, file_id: ScanId):
        """One file: its signals, findings, neighbours and recent commits."""
        scan = find_report(scan_id)
        files = database.list_files(scan_id)
        file = next((f for f in files if f["id"] == file_id), None)
        if file is None:
            raise HTTPException(404, "That file is not part of this scan.")
        return reports.diagnosis(
            scan, file, files, database.list_links(scan_id), database.list_findings(scan_id),
            database.list_file_commits(scan_id, file["path"]))

    @app.get("/api/scans/{scan_id}/treatment", response_model=Treatment, responses=no_report)
    def get_treatment(scan_id: ScanId):
        """What to fix first, with a reason for each."""
        scan = find_report(scan_id)
        return reports.treatment(
            scan, database.list_files(scan_id), database.list_findings(scan_id))

    @app.get("/api/scans/{scan_id}/compare/{old_id}", response_model=Comparison,
             responses={400: {"model": Problem}, **no_report})
    def compare_scans(scan_id: ScanId, old_id: ScanId):
        """What changed since an earlier scan of the same repository."""
        new, old = find_report(scan_id), find_report(old_id)
        if new["repository_id"] != old["repository_id"]:
            raise HTTPException(400, "These two scans are of different repositories.")
        return reports.compare(
            new, old, database.list_files(scan_id), database.list_files(old_id),
            database.list_findings(scan_id), database.list_findings(old_id))

    return app
