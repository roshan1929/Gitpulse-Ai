"""Run CodeBERT on a random sample of the ApacheJIT commits.

    python -m training.build_code_vectors data/commits.csv.gz clones/ data/code_vectors.npz

The sample is drawn separately from the training, tuning and test years, and
keeps the real share of buggy commits in each.
"""

import argparse
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pandas as pd

from gitpulse.code_text import changed_code
from gitpulse.codebert import CodeBert
from gitpulse.features import run_git
from training.train import SEED, TRAIN_UNTIL, TUNE_UNTIL

SAMPLE = {"train": 12_000, "tune": 4_000, "test": 8_000}
CHUNK = 1_000


def draw_sample(data: pd.DataFrame, share: float = 1.0) -> pd.DataFrame:
    period = np.select([data["year"] <= TRAIN_UNTIL, data["year"] <= TUNE_UNTIL],
                       ["train", "tune"], "test")
    parts = [data[period == name].sample(int(size * share), random_state=SEED)
             for name, size in SAMPLE.items()]
    # Shuffled, so that a run that is stopped early still covers every period.
    return pd.concat(parts).sample(frac=1, random_state=SEED)


def read_code(commits: pd.DataFrame, clones: Path) -> list[tuple[str, str]]:
    folders = {"hadoop": ["hadoop", "hadoop-hdfs", "hadoop-mapreduce"]}
    jobs = []
    for project, rows in commits.groupby("project"):
        left = set(rows["commit_id"])
        for folder in folders.get(project, [project]):
            repo = str(clones / folder)
            here = left & _commits_in(repo)
            left -= here
            jobs.append((repo, sorted(here)))
        if left:
            raise SystemExit(f"{len(left)} commits of {project} were not found")
    code = {}
    with ThreadPoolExecutor(4) as pool:
        for part in pool.map(lambda job: changed_code(*job) if job[1] else {}, jobs):
            code |= part
    return [code[sha] for sha in commits["commit_id"]]


def _commits_in(repo: str) -> set[str]:
    return set(run_git(repo, "rev-list", "--all").decode().split())


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("data", type=Path)
    parser.add_argument("clones", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--share", type=float, default=1.0, help="use less of the sample")
    args = parser.parse_args()

    commits = draw_sample(pd.read_csv(args.data), args.share)
    started = time.time()
    code = read_code(commits, args.clones)
    empty = sum(not any(c) for c in code)
    print(f"Read {len(code):,} changes in {time.time() - started:.0f} s; {empty} have no Java lines",
          flush=True)

    ids, vectors = commits["commit_id"].to_numpy(str), []
    if args.output.exists():  # carry on from a run that was stopped
        saved = np.load(args.output)
        if np.array_equal(saved["commit_id"], ids[: len(saved["commit_id"])]):
            vectors = [saved["vectors"]]
    first, started = sum(map(len, vectors)), time.time()

    bert = CodeBert()
    for start in range(first, len(code), CHUNK):
        vectors.append(bert.vectors(code[start : start + CHUNK]).astype(np.float16))
        done = start + len(vectors[-1])
        pace = (time.time() - started) / (done - first)
        print(f"{done:,} of {len(code):,}, {pace:.3f} s each", flush=True)
        np.savez_compressed(args.output, commit_id=ids[:done], vectors=np.concatenate(vectors))


if __name__ == "__main__":
    main()
