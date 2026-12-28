"""Check the formulas against numbers worked out by hand."""

import copy

import pytest

from gitpulse.features import Commit, FileChange
from gitpulse.health import (
    FileHealth, Settings, health_index, health_status, history_signals, load_settings,
    score_files, security_signal,
)

SETTINGS = load_settings()
DAY = 86_400


def test_worked_example_from_the_blueprint():
    files = [
        FileHealth("LoginService", 0.6, 0.5, 0.8, 0.4, has_high_finding=True),
        FileHealth("QueryHelper", 0.3, 0.4, 0.5, 0.2),
        FileHealth("CartService", 0, 0.4, 0.6, 0.2),
        FileHealth("HomePage", 0, 0.2, 0.1, 0),
        FileHealth("PriceUtils", 0, 0.1, 0.2, 0),
    ]
    links = {("CartService", "LoginService"), ("HomePage", "LoginService"),
             ("LoginService", "QueryHelper"), ("CartService", "PriceUtils")}
    score_files(files, links, SETTINGS)
    assert [f.used_by for f in files] == [2, 1, 0, 0, 1]
    assert [f.health for f in files] == pytest.approx([40, 64, 74, 92, 93])
    assert [f.reach for f in files] == [2, 3, 0, 0, 1]
    assert [round(f.priority) for f in files] == [48, 26, 0, 0, 0]
    index = health_index(files, ["high"], SETTINGS)
    assert (round(index.average, 1), index.worst, index.library_points) == (68.0, 40, 5)
    assert round(index.value, 1) == 54.6
    assert health_status(index.value, SETTINGS) == "unwell"
    assert index.average + sum(index.lost.values()) == pytest.approx(100)


def test_findings_combine_without_passing_one():
    assert security_signal(["high", "medium"], SETTINGS) == pytest.approx(0.72)
    assert security_signal([], SETTINGS) == 0
    assert 0.99 < security_signal(["high"] * 20, SETTINGS) < 1


def test_harm_travels_to_users_and_fades():
    files = [FileHealth(name) for name in "abcde"]
    files[0].security = 0.6
    # b uses a, c uses b, and so on. a also uses e, which makes a circle.
    links = {("b", "a"), ("c", "b"), ("d", "c"), ("e", "d"), ("a", "e")}
    score_files(files, links, SETTINGS)
    assert [f.exposure for f in files] == pytest.approx([0.6, 0.3, 0.15, 0.075, 0])
    assert [f.reach for f in files] == [3] * 5


def test_the_strongest_source_wins():
    files = [FileHealth("a", 0.6), FileHealth("b", 0.3), FileHealth("c")]
    score_files(files, {("c", "a"), ("c", "b")}, SETTINGS)
    assert files[2].exposure == pytest.approx(0.3)


def commit(sha, day, *paths, subject="change", old=None):
    return Commit(sha, day * DAY, "asha", "Asha", subject,
                  [FileChange(p, 1, 0, old) for p in paths])


def test_history_signals():
    history = [
        commit("1", 0, "a", subject="Fix crash"),
        commit("2", 500, "a", "b"),
        commit("3", 600, "a", subject="prefix the names"),  # "prefix" is not "fix"
        commit("4", 700, "a", subject="bugfix for login"),
    ]
    signals = history_signals({"a": 100, "b": 50, "c": 10}, history,
                              {"3": 0.2, "4": 0.6}, 700 * DAY, SETTINGS)
    assert signals["a"] == pytest.approx((0.4, 1.0, 0.4))
    assert signals["b"] == pytest.approx((0, 0.25, 0))
    assert signals["c"] == (0, 0, 0)


def test_history_follows_a_renamed_file():
    history = [commit("1", 0, "old", subject="fix"), commit("2", 1, "new", old="old")]
    assert history_signals({"new": 1}, history, {"1": 0.5, "2": 0.1}, DAY, SETTINGS)["new"] \
        == pytest.approx((0.3, 0, 0.2))


def test_index_stays_in_range():
    files = [FileHealth("a", 1, 1, 1, 1)]
    score_files(files, set(), SETTINGS)
    assert health_index(files, ["high"] * 9, SETTINGS).value == 0
    assert health_index([FileHealth("a")], ["high"] * 9, SETTINGS).value == 85


def test_status_uses_the_number_people_see():
    assert [health_status(v, SETTINGS) for v in (79.5, 79.4, 59.5, 59.4)] == [
        "healthy", "needs attention", "needs attention", "unwell"]


def test_changed_weights_change_the_version_and_must_add_up():
    values = copy.deepcopy(SETTINGS.values)
    values["file_weights"] |= {"security": 0.5, "recent_risk": 0.2}
    assert Settings(values).version != SETTINGS.version
    values["file_weights"]["security"] = 0.9
    with pytest.raises(ValueError, match="add up to 1"):
        Settings(values)


def test_a_high_finding_holds_the_whole_index_down():
    files = [FileHealth("bad", 0.6, has_high_finding=True), *(FileHealth(str(i)) for i in range(99))]
    score_files(files, set(), SETTINGS)
    index = health_index(files, [], SETTINGS)
    assert (index.value, index.limited) == (59, True)
    assert health_status(index.value, SETTINGS) == "unwell"
    assert health_index(files[1:], [], SETTINGS).value == 100
