"""Check a GitHub link and copy the repository, without ever running its code."""

from __future__ import annotations

import os
import re
import signal
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from gitpulse.features import GitError, run_git

INTERRUPTED = "The scan was interrupted. Please start it again."
MAX_SECONDS = 300
MAX_BYTES = 500 * 1024 * 1024
MAX_COMMITS = 50_000

LINK = re.compile(
    r"https://github\.com/(?P<owner>[A-Za-z0-9][A-Za-z0-9-]{0,38})"
    r"/(?P<name>[A-Za-z0-9._-]{1,100}?)(?:\.git)?/?"
)


class ReadError(RuntimeError):
    """The repository cannot be scanned. The message is written for the user."""


class Stopped(ReadError):
    """The program is closing."""


@dataclass(frozen=True)
class GitHubLink:
    owner: str
    name: str

    @property
    def url(self) -> str:
        return f"https://github.com/{self.owner}/{self.name}"


def parse_link(text: str) -> GitHubLink:
    match = LINK.fullmatch(text.strip())
    if not match or match["name"] in {".", ".."}:
        raise ValueError(
            "Enter the link of a public GitHub repository, like https://github.com/owner/name"
        )
    return GitHubLink(match["owner"], match["name"])


def copy_repository(
    url: str,
    target: Path,
    stop: threading.Event,
    max_seconds: float = MAX_SECONDS,
    max_bytes: int = MAX_BYTES,
) -> None:
    """Download the full history of the default branch into ``target``.

    ``--bare`` downloads the history without unpacking the project's files.
    The link is passed to git as one plain argument, never through a shell.
    """
    process = subprocess.Popen(
        ["git",
         "-c", "credential.helper=",  # public repositories only: use no saved passwords
         "-c", "protocol.allow=never", "-c", "protocol.https.allow=always",
         "clone", "--quiet", "--bare", "--single-branch", "--no-tags",
         "--", url, str(target)],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
        env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": "", "SSH_ASKPASS": "",
             "LC_ALL": "C"},
        start_new_session=True,
    )
    deadline = time.monotonic() + max_seconds
    try:
        while True:
            try:
                _, errors = process.communicate(timeout=0.5)
                break
            except subprocess.TimeoutExpired:
                if stop.is_set():
                    raise Stopped(INTERRUPTED) from None
                if time.monotonic() > deadline:
                    raise ReadError(
                        f"Copying took longer than {max_seconds / 60:.0f} minutes, so it was stopped."
                    ) from None
                _check_size(target, max_bytes)
    finally:
        if process.poll() is None:
            _kill(process)
    if process.returncode != 0:
        raise ReadError(_explain(url, errors.decode("utf-8", "replace")))
    _check_size(target, max_bytes)


def count_commits(repo: Path, max_commits: int = MAX_COMMITS) -> int:
    try:
        count = int(run_git(str(repo), "rev-list", "--count", "HEAD"))
    except GitError:
        raise ReadError("This repository is empty, so there is nothing to scan.") from None
    if count > max_commits:
        raise ReadError(
            f"This repository has {count:,} commits. GitPulse AI scans up to {max_commits:,}."
        )
    return count


def _check_size(folder: Path, max_bytes: int) -> None:
    size = 0
    for parent, _, names in os.walk(folder):
        for name in names:
            try:
                size += os.path.getsize(os.path.join(parent, name))
            except OSError:
                pass  # git moved or removed a temporary file while we were looking
    if size > max_bytes:
        raise ReadError(
            f"This repository is larger than {max_bytes // 1024**2} MB, so it was not scanned."
        )


def _kill(process: subprocess.Popen) -> None:
    """Stop git and the helper programs it started."""
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(process.pid)], capture_output=True)
    else:
        os.killpg(process.pid, signal.SIGKILL)
    process.communicate()


def _explain(url: str, errors: str) -> str:
    text = errors.lower()
    if any(s in text for s in ("not found", "could not read username", "authentication failed",
                               "terminal prompts disabled")):
        return f"GitHub has no public repository at {url}"
    if any(s in text for s in ("could not resolve host", "failed to connect", "timed out")):
        return "Could not reach GitHub. Check the internet connection and try again."
    last_line = (errors.strip().splitlines() or ["git gave no reason"])[-1]
    return f"Could not copy the repository: {last_line}"
