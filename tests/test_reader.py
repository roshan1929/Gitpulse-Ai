import threading
import time

import pytest

from gitpulse import reader
from gitpulse.reader import ReadError, Stopped, copy_repository, count_commits, parse_link
from tests.test_features import lines, repo  # noqa: F401


@pytest.mark.parametrize("text", [
    "https://github.com/apache/commons-csv",
    " https://github.com/apache/commons-csv/ ",
    "https://github.com/apache/commons-csv.git",
])
def test_good_links_become_one_address(text):
    assert parse_link(text).url == "https://github.com/apache/commons-csv"


@pytest.mark.parametrize("text", [
    "", "commons-csv", "http://github.com/a/b", "https://github.com/a",
    "https://github.com/a/b/tree/main", "https://github.com/a/..", "https://github.com/a/b?x=1",
    "https://gitlab.com/a/b", "https://github.com.evil.com/a/b", "https://user@github.com/a/b",
    "https://github.com@evil.com/a/b", "https://github.com/-a/b", "https://github.com/a/b\n--x",
    "file:///etc", "ext::sh -c id", "--upload-pack=id",
])
def test_bad_links_are_refused(text):
    with pytest.raises(ValueError):
        parse_link(text)


@pytest.fixture
def fake_git(tmp_path, monkeypatch):
    """Replace git with a small script, to act out a slow or a very large download."""
    def install(script):
        folder = tmp_path / "bin"
        folder.mkdir()
        (folder / "git").write_text("#!/bin/sh\nfor target; do :; done\n" + script)
        (folder / "git").chmod(0o755)
        monkeypatch.setenv("PATH", f"{folder}:/usr/bin:/bin")
    return install


def test_slow_copy_is_stopped(fake_git, tmp_path):
    fake_git("sleep 30")
    started = time.monotonic()
    with pytest.raises(ReadError, match="took longer"):
        copy_repository("x", tmp_path / "copy", threading.Event(), max_seconds=0.1)
    assert time.monotonic() - started < 5


def test_large_copy_is_stopped(fake_git, tmp_path):
    fake_git('mkdir "$target"; head -c 5000 /dev/zero > "$target/pack"; sleep 30')
    with pytest.raises(ReadError, match="larger than"):
        copy_repository("x", tmp_path / "copy", threading.Event(), max_bytes=1000)


def test_copy_stops_when_the_program_closes(fake_git, tmp_path):
    fake_git("sleep 30")
    stop = threading.Event()
    stop.set()
    with pytest.raises(Stopped):
        copy_repository("x", tmp_path / "copy", stop)


def test_only_https_is_allowed(repo, tmp_path):
    with pytest.raises(ReadError):
        copy_repository(f"file://{repo.path}", tmp_path / "copy", threading.Event())
    assert not (tmp_path / "copy").exists()


def test_git_errors_are_explained():
    explain = reader._explain
    assert "no public repository" in explain("u", "fatal: could not read Username for 'https://github.com'")
    assert "internet" in explain("u", "fatal: Could not resolve host: github.com")
    assert "disk full" in explain("u", "warning: x\nfatal: disk full\n")


def test_empty_and_oversized_histories_are_refused(repo):
    with pytest.raises(ReadError, match="empty"):
        count_commits(repo.path)
    repo.commit("Asha", 0, {"a.java": lines(1)})
    repo.commit("Asha", 1, {"a.java": lines(2)})
    assert count_commits(repo.path) == 2
    with pytest.raises(ReadError, match="up to 1"):
        count_commits(repo.path, max_commits=1)
