"""Run one scan from link to saved results, in the background."""

from __future__ import annotations

import hashlib
import logging
import tempfile
import threading
from collections.abc import Callable
from functools import lru_cache
from pathlib import Path

from gitpulse.checkup import make_checkup
from gitpulse.database import Database
from gitpulse.features import measure_history, resolve_commit, run_git
from gitpulse.health import load_settings
from gitpulse.project_files import TooManyFiles, read_project
from gitpulse.reader import (
    INTERRUPTED, GitHubLink, ReadError, Stopped, copy_repository, count_commits,
)
from gitpulse.risk import CODEBERT_MODEL, READABLE_MODEL, RiskModel
from gitpulse.security import check_code, check_libraries

log = logging.getLogger(__name__)

LATEST_COMMITS = 200
MODELS = {"readable": READABLE_MODEL, "codebert": CODEBERT_MODEL}
STEPS = {
    "copying": "Copying the repository",
    "measuring": "Reading the commit history",
    "scoring": "Scoring the latest commits",
    "code_check": "Checking the code for security problems",
    "library_check": "Checking the libraries for known vulnerabilities",
    "health": "Working out the health of each file",
    "saving": "Saving the results",
}

Copy = Callable[[str, Path, threading.Event], None]


@lru_cache(maxsize=None)
def load_model(name: str) -> tuple[RiskModel, str]:
    """Load a model once and keep it. Its version comes from the file's content."""
    try:
        model = RiskModel(codebert=name == "codebert")
    except ImportError:
        raise ReadError(
            "CodeBERT is not installed. Run: pip install -r requirements-codebert.txt"
        ) from None
    except OSError:
        raise ReadError("The CodeBERT model could not be downloaded.") from None
    return model, f"{name}-{hashlib.sha256(MODELS[name].read_bytes()).hexdigest()[:12]}"


class Scanner:
    def __init__(self, database: Database, copy: Copy = copy_repository):
        self.database = database
        self.copy = copy
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self, link: GitHubLink, model: str) -> int:
        """Create a scan and return its number at once. The work continues in a thread."""
        scan_id = self.database.create_scan(link.url, link.owner, link.name, model)
        self._thread = threading.Thread(
            target=self._run, args=(scan_id, link.url, model), daemon=True)
        self._thread.start()
        return scan_id

    def wait(self, seconds: float | None = None) -> None:
        if self._thread:
            self._thread.join(seconds)

    def close(self) -> None:
        self._stop.set()
        self.wait(10)

    def _run(self, scan_id: int, url: str, model: str) -> None:
        try:
            with tempfile.TemporaryDirectory(
                prefix="gitpulse-", ignore_cleanup_errors=True
            ) as folder:
                self._scan(scan_id, url, model, Path(folder) / "repository.git")
        except ReadError as error:
            self.database.fail_scan(scan_id, str(error))
        except Exception:
            log.exception("Scan %s failed", scan_id)
            self.database.fail_scan(
                scan_id, "Something went wrong inside GitPulse AI. The server log has the details.")

    def _step(self, scan_id: int, step: str) -> None:
        if self._stop.is_set():
            raise Stopped(INTERRUPTED)
        self.database.start_step(scan_id, step)

    def _scan(self, scan_id: int, url: str, model_name: str, folder: Path) -> None:
        try:
            settings = load_settings()
        except (ValueError, KeyError) as error:
            raise ReadError(f"The health settings file has a mistake: {error}") from None

        self._step(scan_id, "copying")
        self.copy(url, folder, self._stop)

        self._step(scan_id, "measuring")
        repo = str(folder)
        count = count_commits(folder)
        version = resolve_commit(repo, "HEAD")
        history = measure_history(repo, version)

        self._step(scan_id, "scoring")
        model, model_version = load_model(model_name)
        results = model.score_history(repo, history, last=LATEST_COMMITS)

        self._step(scan_id, "code_check")
        try:
            project = read_project(repo, version)
        except TooManyFiles:
            raise ReadError("This repository has too much Java code to scan.") from None
        code = check_code(project.java, folder.parent, self._stop)

        self._step(scan_id, "library_check")
        libraries = check_libraries(project, folder.parent, self._stop)

        self._step(scan_id, "health")
        now = int(run_git(repo, "log", "-1", "--format=%ct", version))
        checkup = make_checkup(project, history, results, now, code, libraries, settings)

        self._step(scan_id, "saving")
        self.database.finish_scan(
            scan_id, results, checkup, model_version=model_version, version_scanned=version,
            commits_in_history=count, warnings=_warnings(results) + checkup.warnings)


def _warnings(results: list[dict]) -> list[str]:
    if not results:
        return ["No commit in this repository could be scored."]
    if not any(f["path"].endswith(".java") for r in results for f in r["files"]):
        return ["None of the scored commits changes a Java file. The model learned only from "
                "commits that change Java, so treat these scores with care."]
    return []
