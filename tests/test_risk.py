import numpy as np
import pytest

from gitpulse.code_text import changed_code
from gitpulse.features import FEATURE_NAMES, measure_history
from gitpulse.risk import REASONS, NothingToScore, RiskModel
from tests.test_features import lines, repo  # noqa: F401


@pytest.fixture(scope="module")
def model():
    return RiskModel()


def test_every_feature_has_a_readable_reason(model):
    assert model.features == FEATURE_NAMES == list(REASONS)


def test_score_has_reasons_and_cautions(repo, model):
    repo.commit("Asha", 0, {"src/a.java": lines(5)})
    repo.commit("Ben", 1, {"notes.txt": lines(3)})
    result = model.score_commit(repo.path)
    assert 0 <= result["risk"] <= 1
    assert len(result["reasons"]) == 3
    assert any("Java" in c for c in result["cautions"])
    assert any("Short history" in c for c in result["cautions"])


def test_single_and_bulk_scores_agree(repo, model):
    for day in range(5):
        repo.commit("Asha", day, {f"src/{day % 2}.java": lines(5 + day * 20)})
    bulk = {r["commit"]: r["risk"] for r in model.score_repository(repo.path)}
    assert len(bulk) == 5
    for commit in measure_history(repo.path):
        assert model.score_commit(repo.path, commit.sha)["risk"] == bulk[commit.sha]
    assert model.score_repository(repo.path, last=0) == []


def test_merge_is_refused(repo, model):
    repo.commit("Asha", 0, {"a.java": "x\n"})
    repo.git("checkout", "-b", "side")
    repo.commit("Asha", 1, {"b.java": "x\n"})
    repo.git("checkout", "main")
    repo.commit("Asha", 2, {"c.java": "x\n"})
    env = {f"GIT_{who}_{what}": "a@example.com" for who in ("AUTHOR", "COMMITTER") for what in ("NAME", "EMAIL")}
    repo.git("merge", "--no-ff", "-m", "merge", "side", **env)
    with pytest.raises(NothingToScore):
        model.score_commit(repo.path)


def test_changed_code_reads_java_only(repo):
    repo.commit("Asha", 0, {"a.java": "int x = 1;\n-- y;\n", "b.txt": "hello\n"})
    repo.commit("Asha", 1, {"a.java": "int x = 2;\n-- y;\n"})
    repo.commit("Asha", 2, {"b.txt": "bye\n"})
    shas = [c.sha for c in measure_history(repo.path)]
    code = changed_code(repo.path, shas)
    assert code[shas[0]] == ("int x = 1;\n-- y;", "")
    assert code[shas[1]] == ("int x = 2;", "int x = 1;")
    assert code[shas[2]] == ("", "")


def test_codebert_effects_are_one_reason(repo):
    pytest.importorskip("transformers")
    try:
        model = RiskModel(codebert=True)
    except OSError:
        pytest.skip("CodeBERT is not downloaded")
    repo.commit("Asha", 0, {"src/a.java": "class A { int f() { return 1; } }\n"})
    result = model.score_commit(repo.path)
    assert 0 <= result["risk"] <= 1
    names = {r["feature"] for r in result["reasons"]}
    assert names <= {*FEATURE_NAMES, "code_itself"}

    history = measure_history(repo.path)
    code = changed_code(repo.path, [history[0].sha])[history[0].sha]
    readable = [[history[0].features[n] for n in FEATURE_NAMES]]
    table = np.hstack([readable, model.pca.transform(model.bert.vectors([code]))])
    effects = model._effects(table)
    assert effects.shape == (1, len(FEATURE_NAMES) + 1)
    average = model.explainer.expected_value[1]
    assert average + effects.sum() == pytest.approx(result["risk"], abs=1e-3)
