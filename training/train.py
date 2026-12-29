"""Train, compare and save the commit risk model.

    python -m training.train data/commits.csv.gz

Commits are split by date: the oldest train the models, the next two years
choose the settings, and the newest three years are used only for the final test.
"""

import argparse
import json
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from sklearn.ensemble import HistGradientBoostingClassifier, RandomForestClassifier
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import (
    average_precision_score, brier_score_loss, f1_score, matthews_corrcoef,
    precision_recall_curve, precision_score, recall_score, roc_auc_score,
)
from sklearn.model_selection import ParameterGrid
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import FunctionTransformer, StandardScaler
from sklearn.tree import DecisionTreeClassifier

from gitpulse.features import FEATURE_NAMES

SEED = 42
TRAIN_UNTIL = 2014
TUNE_UNTIL = 2016
ROOT = Path(__file__).resolve().parent.parent


def logistic_regression(**settings):
    return make_pipeline(
        FunctionTransformer(np.log1p, feature_names_out="one-to-one"),
        StandardScaler(),
        LogisticRegression(max_iter=1000, **settings),
    )


CANDIDATES = {
    "Logistic Regression": (logistic_regression, {"alpha": [0.1, 1.0, 10.0, 100.0]}),
    "Decision Tree": (
        lambda **s: DecisionTreeClassifier(random_state=SEED, **s),
        {"max_depth": [4, 6, 8, 12], "min_samples_leaf": [50, 200]},
    ),
    "Random Forest": (
        lambda **s: RandomForestClassifier(200, n_jobs=-1, random_state=SEED, **s),
        {"min_samples_leaf": [5, 20, 50], "max_features": ["sqrt", 0.5]},
    ),
    "Gradient Boosting": (
        lambda **s: HistGradientBoostingClassifier(
            random_state=SEED, early_stopping=False, **s
        ),
        {"learning_rate": [0.05], "max_iter": [100, 200, 400],
         "max_leaf_nodes": [7, 15, 31], "min_samples_leaf": [50]},
    ),
}


def commit_size(data):
    return (data["lines_added"] + data["lines_deleted"]).to_numpy(float)


def best_f1_threshold(y, score):
    precision, recall, thresholds = precision_recall_curve(y, score)
    f1 = 2 * precision * recall / np.maximum(precision + recall, 1e-12)
    return float(thresholds[np.argmax(f1[:-1])])


def evaluate(y, score, threshold):
    flagged = score >= threshold
    top = np.argsort(-score, kind="stable")[: len(y) // 5]
    return {
        "pr_auc": average_precision_score(y, score),
        "roc_auc": roc_auc_score(y, score),
        "precision": precision_score(y, flagged),
        "recall": recall_score(y, flagged),
        "f1": f1_score(y, flagged),
        "mcc": matthews_corrcoef(y, flagged),
        "flagged_share": flagged.mean(),
        "top20_precision": y[top].mean(),
        "top20_recall": y[top].sum() / y.sum(),
    }


def bootstrap_difference(y, a, b, metric, rounds=300):
    """95% range for how much score ``a`` beats score ``b``."""
    rng = np.random.default_rng(SEED)
    samples = (rng.integers(0, len(y), len(y)) for _ in range(rounds))
    gaps = [metric(y[i], a[i]) - metric(y[i], b[i]) for i in samples]
    return [float(v) for v in np.percentile(gaps, [2.5, 97.5])]


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data", type=Path)
    args = parser.parse_args()

    data = pd.read_csv(args.data)
    train = data[data["year"] <= TRAIN_UNTIL]
    tune = data[data["year"].between(TRAIN_UNTIL + 1, TUNE_UNTIL)]
    test = data[data["year"] > TUNE_UNTIL]
    y_train, y_tune, y_test = (d["buggy"].to_numpy(int) for d in (train, tune, test))
    report = {"split": {
        name: {"commits": len(d), "buggy_share": d["buggy"].mean(),
               "years": [int(d["year"].min()), int(d["year"].max())]}
        for name, d in (("train", train), ("tune", tune), ("test", test))
    }}

    # 1. Choose settings and thresholds on the tuning years.
    models, tuned, thresholds, results = {}, {}, {}, {}
    for name, (build, grid) in CANDIDATES.items():
        fitted = []
        for settings in ParameterGrid(grid):
            model = build(**settings).fit(train[FEATURE_NAMES], y_train)
            score = model.predict_proba(tune[FEATURE_NAMES])[:, 1]
            fitted.append((average_precision_score(y_tune, score), settings, model, score))
        pr_auc, settings, models[name], tuned[name] = max(fitted, key=lambda f: f[0])
        thresholds[name] = best_f1_threshold(y_tune, tuned[name])
        results[name] = {"settings": settings, "tuning_pr_auc": pr_auc}
        print(f"{name}: {settings}, tuning PR-AUC {pr_auc:.3f}", flush=True)
    winner = max(results, key=lambda n: results[n]["tuning_pr_auc"])

    # 2. Test every model once on the newest years.
    scores = {n: m.predict_proba(test[FEATURE_NAMES])[:, 1] for n, m in models.items()}
    for name, score in scores.items():
        results[name]["test"] = evaluate(y_test, score, thresholds[name])
        results[name]["test"]["brier"] = brier_score_loss(y_test, score)
    size, rule = commit_size(test), "Commit size rule"
    size_limit = best_f1_threshold(y_tune, commit_size(tune))
    results[rule] = {"settings": {"lines_changed_at_least": size_limit},
                     "tuning_pr_auc": average_precision_score(y_tune, commit_size(tune)),
                     "test": evaluate(y_test, size, size_limit)}
    best = scores[winner]
    report |= {
        "chosen_model": winner,
        "models": results,
        "gain_over_size_rule_95": {
            "pr_auc": bootstrap_difference(y_test, best, size, average_precision_score),
            "roc_auc": bootstrap_difference(y_test, best, size, roc_auc_score),
        },
    }

    # 3. How steady is the result across years, projects and unseen projects?
    def by_group(column):
        out = {}
        for key, rows in test.groupby(column):
            mask = (test[column] == key).to_numpy()
            out[str(key)] = {
                "commits": len(rows), "buggy_share": rows["buggy"].mean(),
                "model_roc_auc": roc_auc_score(y_test[mask], best[mask]),
                "size_rule_roc_auc": roc_auc_score(y_test[mask], size[mask]),
            }
        return out

    report["by_year"], report["by_project"] = by_group("year"), by_group("project")
    build, settings = CANDIDATES[winner][0], results[winner]["settings"]
    for project, row in report["by_project"].items():
        others, own = train[train["project"] != project], test[test["project"] == project]
        model = build(**settings).fit(others[FEATURE_NAMES], others["buggy"])
        row["model_roc_auc_project_never_seen"] = roc_auc_score(
            own["buggy"], model.predict_proba(own[FEATURE_NAMES])[:, 1]
        )

    # 4. What the leaky "fix" column would have added.
    with_fix = [*FEATURE_NAMES, "fix"]
    leaky = build(**settings).fit(train[with_fix].astype(float), y_train)
    leaky_score = leaky.predict_proba(test[with_fix].astype(float))[:, 1]
    report["with_leaky_fix_column"] = {
        "pr_auc": average_precision_score(y_test, leaky_score),
        "roc_auc": roc_auc_score(y_test, leaky_score),
    }

    # 5. Does a score of 0.3 really mean 3 in 10?
    bins = pd.qcut(best, 10, labels=False, duplicates="drop")
    report["calibration"] = [
        {"mean_score": best[bins == b].mean(), "real_buggy_share": y_test[bins == b].mean()}
        for b in np.unique(bins)
    ]
    report["mean_score_vs_real"] = [best.mean(), y_test.mean()]

    # Medium starts at the median tuning score, high at the top fifth.
    levels = {"medium": float(np.quantile(tuned[winner], 0.5)),
              "high": float(np.quantile(tuned[winner], 0.8))}
    report["levels"] = {}
    level = np.select([best >= levels["high"], best >= levels["medium"]], ["high", "medium"], "low")
    for name in ("low", "medium", "high"):
        mask = level == name
        report["levels"][name] = {"starts_at": levels.get(name, 0.0),
                                  "share_of_test_commits": mask.mean(),
                                  "real_buggy_share": y_test[mask].mean()}

    ROOT.joinpath("models").mkdir(exist_ok=True)
    ROOT.joinpath("results").mkdir(exist_ok=True)
    joblib.dump({"name": winner, "model": models[winner], "features": FEATURE_NAMES,
                 "levels": levels}, ROOT / "models" / "risk_model.joblib", compress=3)
    text = json.dumps(report, indent=2, default=float)
    ROOT.joinpath("results", "metrics.json").write_text(text + "\n")
    pd.DataFrame({"commit_id": test["commit_id"], "buggy": y_test, "size": size,
                  **scores}).round(5).to_csv(ROOT / "results" / "test_scores.csv.gz", index=False)
    print(text)


if __name__ == "__main__":
    main()
