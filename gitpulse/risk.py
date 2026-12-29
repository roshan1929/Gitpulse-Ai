"""Score commits with the trained model and explain each score.

    python -m gitpulse.risk path/to/repository HEAD
    python -m gitpulse.risk path/to/repository --last 20 --codebert
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
import shap

from gitpulse.code_text import changed_code
from gitpulse.features import FEATURES, Commit, measure_history, resolve_commit

MODELS = Path(__file__).resolve().parent.parent / "models"
READABLE_MODEL = MODELS / "risk_model.joblib"
CODEBERT_MODEL = MODELS / "risk_model_codebert.joblib"
CODE_ITSELF = "code_itself"
MAX_FILES, MAX_LINES = 100, 10_000  # ApacheJIT leaves out larger commits
SHORT_HISTORY = 100

REASONS = {
    "lines_added": "{:,.0f} lines added",
    "lines_deleted": "{:,.0f} lines deleted",
    "files_changed": "{:,.0f} file(s) changed",
    "directories_changed": "{:,.0f} folder(s) changed",
    "subsystems_changed": "{:,.0f} top-level folder(s) changed",
    "change_spread": "spread of the change across files is {:.1f} (0 means all in one file)",
    "file_size_before": "changed files had {:,.0f} lines on average before this commit",
    "previous_developers": "{:,.0f} people changed these files before",
    "days_since_last_change": "files were last changed {:,.0f} days ago on average",
    "previous_changes": "files were changed {:,.0f} times before on average",
    "author_commits": "author has {:,.0f} earlier commits in this repository",
    "author_recent_commits": "author made {:,.0f} commits in the last 90 days",
    "author_subsystem_commits": "author has {:,.0f} earlier commits in this part of the code",
}


class NothingToScore(ValueError):
    """The commit is a merge or changes no files."""


class RiskModel:
    """Scores commits from the readable numbers, or from those plus CodeBERT."""

    def __init__(self, codebert: bool = False):
        saved = joblib.load(CODEBERT_MODEL if codebert else READABLE_MODEL)
        self.bert = self.pca = None
        if codebert:
            from gitpulse.codebert import CodeBert  # needs requirements-codebert.txt

            self.bert, self.pca = CodeBert(), saved["pca"]
        self.model = saved["model"]
        self.features = saved["features"]
        self.levels = saved["levels"]
        self.explainer = shap.TreeExplainer(self.model)

    def score_commit(self, repo: str, ref: str = "HEAD") -> dict:
        sha = resolve_commit(repo, ref)
        history = measure_history(repo, sha)
        # Git lists parents first, so a scored commit is always the last one.
        if not history or history[-1].sha != sha or not history[-1].features:
            raise NothingToScore(f"{sha[:10]} is a merge or changes no files")
        return self._score(repo, [history[-1]], len(history))[0]

    def score_repository(self, repo: str, ref: str = "HEAD", last: int | None = None) -> list[dict]:
        """Score the newest commits, newest first. ``last=None`` scores all of them."""
        return self.score_history(repo, measure_history(repo, ref), last)

    def score_history(self, repo: str, history: list[Commit], last: int | None = None) -> list[dict]:
        """Like ``score_repository``, for a history that was already measured."""
        commits = [c for c in history if c.features]
        if last is not None:
            commits = commits[max(0, len(commits) - last):]
        return self._score(repo, commits[::-1], len(history))

    def _score(self, repo: str, commits: list[Commit], history_length: int) -> list[dict]:
        if not commits:
            return []
        table = pd.DataFrame([c.features for c in commits])[self.features]
        if self.bert:
            code = changed_code(repo, [c.sha for c in commits])
            vectors = self.bert.vectors([code[c.sha] for c in commits])
            table = np.hstack([table.to_numpy(float), self.pca.transform(vectors)])
        risks = self.model.predict_proba(table)[:, 1]
        effects = self._effects(table)
        return [
            {
                "commit": c.sha,
                "author": c.author_name,
                "date": datetime.fromtimestamp(c.time, timezone.utc).isoformat(),
                "subject": c.subject,
                "risk": round(float(risk), 4),
                "level": self._level(risk),
                "reasons": self._reasons(c, effect),
                "cautions": _cautions(c, history_length),
                "features": {k: round(float(v), 2) for k, v in c.features.items()},
                "files": [
                    {"path": f.path, "lines_added": f.added, "lines_deleted": f.deleted}
                    for f in c.changes
                ],
            }
            for c, risk, effect in zip(commits, risks, effects)
        ]

    def _effects(self, table) -> np.ndarray:
        """SHAP values, one column per readable feature and one for all of CodeBERT."""
        effects = self.explainer.shap_values(table)
        if effects.ndim == 3:  # Random Forest gives one set for clean, one for buggy
            effects = effects[:, :, 1]
        if not self.bert:
            return effects
        count = len(self.features)
        return np.column_stack([effects[:, :count], effects[:, count:].sum(axis=1)])

    def _level(self, risk: float) -> str:
        if risk >= self.levels["high"]:
            return "high"
        return "medium" if risk >= self.levels["medium"] else "low"

    def _reasons(self, commit: Commit, effects: np.ndarray, count: int = 3) -> list[dict]:
        if not _changes_java(commit):  # there was no code for CodeBERT to read
            effects = effects[: len(self.features)]
        strongest = np.argsort(-np.abs(effects))[:count]
        reasons = []
        for i in strongest:
            raises = effects[i] > 0
            if i < len(self.features):
                name = self.features[i]
                label, text = FEATURES[name], REASONS[name].format(commit.features[name])
            else:
                name, label = CODE_ITSELF, "The code itself"
                text = f"the changed code looks more like earlier {'buggy' if raises else 'clean'} commits"
            reasons.append({
                "feature": name,
                "label": label,
                "effect": "raises risk" if raises else "lowers risk",
                "strength": round(float(effects[i]), 3),
                "text": text,
            })
        return reasons


def _changes_java(commit: Commit) -> bool:
    return any(c.path.endswith(".java") for c in commit.changes)


def _cautions(commit: Commit, history_length: int) -> list[str]:
    cautions = []
    if not _changes_java(commit):
        cautions.append("No Java files changed. The model learned only from commits that change Java.")
    lines = sum(c.added + c.deleted for c in commit.changes)
    if len(commit.changes) > MAX_FILES or lines > MAX_LINES:
        cautions.append("Very large commit. The model never saw commits of this size.")
    if history_length < SHORT_HISTORY:
        cautions.append("Short history. The author and file history numbers mean little yet.")
    return cautions


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    parser.add_argument("repo")
    parser.add_argument("ref", nargs="?", default="HEAD")
    parser.add_argument("--last", type=int, help="score this many recent commits")
    parser.add_argument("--codebert", action="store_true", help="also read the code with CodeBERT")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()

    model = RiskModel(codebert=args.codebert)
    if args.last is not None:
        results = model.score_repository(args.repo, args.ref, args.last)
    else:
        results = [model.score_commit(args.repo, args.ref)]
    if args.json:
        print(json.dumps(results, indent=2))
        return
    for r in results:
        print(f"{r['commit'][:10]}  {r['risk']:.2f} {r['level']:<6}  {r['subject'][:70]}")
        for reason in r["reasons"]:
            print(f"    {reason['effect']}: {reason['text']}")
        for caution in r["cautions"]:
            print(f"    note: {caution}")


if __name__ == "__main__":
    main()
