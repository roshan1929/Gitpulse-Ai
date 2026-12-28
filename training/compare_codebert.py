"""Does CodeBERT help? Random Forest with and without it, on the same commits.

    python -m training.compare_codebert data/commits.csv.gz data/code_vectors.npz
"""

import argparse
import json
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from sklearn.decomposition import PCA
from sklearn.ensemble import RandomForestClassifier
from sklearn.metrics import average_precision_score, brier_score_loss, roc_auc_score

from gitpulse.features import FEATURE_NAMES
from training.train import (
    ROOT, SEED, TRAIN_UNTIL, TUNE_UNTIL, best_f1_threshold, bootstrap_difference,
    commit_size, evaluate,
)

COMPONENTS = [16, 64]
LEAVES = [5, 20]


def fit_forest(x, y, x_tune, y_tune):
    """Choose the leaf size on the tuning years."""
    fitted = []
    for leaf in LEAVES:
        for max_features in ("sqrt", 0.5):
            model = RandomForestClassifier(200, min_samples_leaf=leaf, max_features=max_features,
                                           n_jobs=-1, random_state=SEED).fit(x, y)
            score = model.predict_proba(x_tune)[:, 1]
            fitted.append((average_precision_score(y_tune, score), model, score,
                           {"min_samples_leaf": leaf, "max_features": max_features}))
    return max(fitted, key=lambda f: f[0])


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data", type=Path)
    parser.add_argument("vectors", type=Path)
    args = parser.parse_args()

    saved = np.load(args.vectors)
    data = pd.read_csv(args.data).set_index("commit_id").loc[saved["commit_id"]]
    vectors = saved["vectors"].astype(np.float32)
    readable, y = data[FEATURE_NAMES].to_numpy(float), data["buggy"].to_numpy(int)
    year = data["year"].to_numpy()
    train, tune, test = year <= TRAIN_UNTIL, (year > TRAIN_UNTIL) & (year <= TUNE_UNTIL), year > TUNE_UNTIL

    # CodeBERT's 768 numbers are squeezed into a few, learned from training years only,
    # so that they do not drown the 13 readable ones.
    options = {"Readable only": [(None, readable)], "CodeBERT only": [], "Readable + CodeBERT": []}
    for count in COMPONENTS:
        pca = PCA(count, random_state=SEED).fit(vectors[train])
        small = pca.transform(vectors)
        options["CodeBERT only"].append((pca, small))
        options["Readable + CodeBERT"].append((pca, np.hstack([readable, small])))

    report, scores, kept = {"commits": {"train": int(train.sum()), "tune": int(tune.sum()),
                                        "test": int(test.sum())}, "models": {}}, {}, {}
    for name, inputs in options.items():
        fits = [(*fit_forest(x[train], y[train], x[tune], y[tune]), pca, x) for pca, x in inputs]
        tuning, model, tuned, settings, pca, x = max(fits, key=lambda f: f[0])
        scores[name] = model.predict_proba(x[test])[:, 1]
        kept[name] = (model, pca, tuned)
        report["models"][name] = {
            "settings": settings | {"codebert_components": pca.n_components if pca else 0},
            "tuning_pr_auc": tuning,
            "test": evaluate(y[test], scores[name], best_f1_threshold(y[tune], tuned))
            | {"brier": brier_score_loss(y[test], scores[name])},
        }
    size = commit_size(data)
    report["models"]["Commit size rule"] = {
        "test": evaluate(y[test], size[test], best_f1_threshold(y[tune], size[tune]))}

    full = joblib.load(ROOT / "models" / "risk_model.joblib")
    full_score = full["model"].predict_proba(data.loc[test, FEATURE_NAMES])[:, 1]
    report["models"][f"{full['name']}, readable only, trained on every commit"] = {
        "test": {"pr_auc": average_precision_score(y[test], full_score),
                 "roc_auc": roc_auc_score(y[test], full_score)}}

    both, plain = scores["Readable + CodeBERT"], scores["Readable only"]
    report["codebert_gain_95"] = {
        "pr_auc": bootstrap_difference(y[test], both, plain, average_precision_score),
        "roc_auc": bootstrap_difference(y[test], both, plain, roc_auc_score),
    }
    model, pca, tuned = kept["Readable + CodeBERT"]
    joblib.dump({"name": "Random Forest + CodeBERT", "model": model, "pca": pca,
                 "features": FEATURE_NAMES,
                 "levels": {"medium": float(np.quantile(tuned, 0.5)),
                            "high": float(np.quantile(tuned, 0.8))}},
                ROOT / "models" / "risk_model_codebert.joblib", compress=3)
    text = json.dumps(report, indent=2, default=float)
    (ROOT / "results" / "codebert_metrics.json").write_text(text + "\n")
    print(text)


if __name__ == "__main__":
    main()
