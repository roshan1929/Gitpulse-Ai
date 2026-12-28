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

    app = FastAPI(title="GitPulse AI", version="0.1.0", lifespan=lifespan)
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

    return app
