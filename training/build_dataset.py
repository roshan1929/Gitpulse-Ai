"""Measure the ApacheJIT commits with GitPulse's own code.

ApacheJIT supplies the commit ids and the buggy / clean labels. The features
are calculated again from the Apache repositories, because some of the published
history features could not be reproduced from the paper's description.

    python -m training.build_dataset apachejit_total.csv clones/ data/commits.csv.gz
"""

import argparse
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

import pandas as pd

from gitpulse.features import FEATURE_NAMES, measure_history

# ApacheJIT files Hadoop's bugs under these two old repositories, although most of
# those commits are in the main one. Commits are therefore matched by id alone.
SAME_PROJECT = {"hadoop-hdfs": "hadoop", "hadoop-mapreduce": "hadoop"}


def measure_repository(path: Path) -> pd.DataFrame:
    rows = [
        {"commit_id": c.sha, "commit_time": c.time, **c.features}
        for c in measure_history(str(path)) if c.features
    ]
    return pd.DataFrame(rows).assign(repository=path.name)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("labels", type=Path)
    parser.add_argument("clones", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--jobs", type=int, default=4)
    args = parser.parse_args()

    labels = pd.read_csv(args.labels)
    labels["repository"] = labels["project"].str.removeprefix("apache/")
    paths = [args.clones / name for name in labels["repository"].unique()]
    with ProcessPoolExecutor(args.jobs) as pool:
        measured = pd.concat(pool.map(measure_repository, paths))
    measured = measured.drop_duplicates("commit_id").drop(columns="repository")

    data = labels[["commit_id", "repository", "buggy", "fix", "year"]].merge(
        measured, on="commit_id"
    )
    data["project"] = data["repository"].replace(SAME_PROJECT)
    data = data.sort_values(["commit_time", "commit_id"])
    columns = ["commit_id", "project", "commit_time", "year", "buggy", "fix"]
    data[columns + FEATURE_NAMES].round(4).to_csv(args.output, index=False)

    print(f"Matched {len(data):,} of {len(labels):,} labelled commits")
    print((data.groupby("repository").size() / labels.groupby("repository").size()).to_string())


if __name__ == "__main__":
    main()
