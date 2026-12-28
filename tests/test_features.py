import os
import subprocess

import pytest

from gitpulse.features import GitError, measure_history

DAY = 86_400
START = 1_600_000_000


@pytest.fixture
def repo(tmp_path):
    class Repo:
        path = str(tmp_path)

        def git(self, *args, **env):
            subprocess.run(["git", "-C", self.path, *args], check=True,
                           capture_output=True, env={**os.environ, **env})

        def commit(self, author, day, files, message="change"):
            for name, text in files.items():
                target = tmp_path / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(text)
            self.git("add", "-A")
            when = f"{START + int(day * DAY)} +0000"
            self.git("commit", "-m", message, GIT_AUTHOR_NAME=author,
                     GIT_AUTHOR_EMAIL="a@example.com", GIT_COMMITTER_NAME=author,
                     GIT_COMMITTER_EMAIL="a@example.com",
                     GIT_AUTHOR_DATE=when, GIT_COMMITTER_DATE=when)

    r = Repo()
    r.git("init", "-b", "main")
    r.git("config", "commit.gpgsign", "false")
    return r


def lines(n, text="line"):
    return "".join(f"{text} {i}\n" for i in range(n))


def test_first_commit_has_no_history(repo):
    repo.commit("Asha", 0, {"src/a.java": lines(4), "docs/b.md": lines(4)})
    f = measure_history(repo.path)[0].features
    assert (f["lines_added"], f["files_changed"], f["subsystems_changed"]) == (8, 2, 2)
    assert f["change_spread"] == pytest.approx(1.0)  # two files, equal share
    for name in ("previous_developers", "previous_changes", "author_commits",
                 "days_since_last_change", "file_size_before"):
        assert f[name] == 0


def test_history_is_counted_from_earlier_commits_only(repo):
    repo.commit("Asha", 0, {"src/a.java": lines(10)})
    repo.commit("Ben", 10, {"src/a.java": lines(12)})
    repo.commit("Asha", 200, {"src/a.java": lines(13)})
    second, third = (c.features for c in measure_history(repo.path)[1:])
    assert second["previous_developers"] == 1
    assert second["author_commits"] == 0
    assert second["file_size_before"] == 10
    assert third["previous_developers"] == 2
    assert third["previous_changes"] == 2
    assert third["days_since_last_change"] == pytest.approx(190)
    assert third["author_commits"] == 1
    assert third["author_recent_commits"] == 0  # the earlier one was 200 days ago


def test_later_commits_do_not_change_earlier_measurements(repo):
    repo.commit("Asha", 0, {"a.java": lines(10)})
    repo.commit("Ben", 1, {"a.java": lines(11)})
    before = [c.features for c in measure_history(repo.path)]
    repo.commit("Asha", 2, {"a.java": lines(50)})
    assert [c.features for c in measure_history(repo.path)][:2] == before


def test_history_follows_a_renamed_file(repo):
    repo.commit("Asha", 0, {"old.java": lines(30)})
    repo.git("mv", "old.java", "new.java")
    repo.commit("Ben", 1, {})
    commit = measure_history(repo.path)[1]
    assert commit.changes[0].old_path == "old.java"
    assert commit.features["lines_added"] == 0
    assert commit.features["previous_changes"] == 1


def test_unusual_names_and_binary_files(repo):
    repo.commit("Asha", 0, {"a b\té.java": lines(3), "x.bin": "\0\1"}, "tab\tand \x01")
    f = measure_history(repo.path)[0].features
    assert (f["files_changed"], f["lines_added"]) == (2, 3)


def test_unknown_commit_is_reported(repo):
    repo.commit("Asha", 0, {"a.java": "x\n"})
    with pytest.raises(GitError):
        measure_history(repo.path, "missing")
    with pytest.raises(GitError):
        measure_history(repo.path, "--all")
