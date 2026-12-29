# Gitpulse-Ai
Gitpulse-Ai powered by claude

Give it the link of a public GitHub repository. It scores the latest commits by how likely they are
to introduce a bug, finds security problems in the code and its libraries, shows how far they could
spread, and gives the project a Health Index from 0 to 100. The dashboard comes next.

## Start the server

You need Git and Python 3.12 or newer. First make a virtual environment, a private folder for this
project's libraries, and switch it on:

```bash
python -m venv .venv
.venv\Scripts\activate         # Windows
source .venv/bin/activate      # Linux or macOS
```

Switch it on again in every new terminal. If Windows PowerShell refuses, use Command Prompt. Then:

```bash
pip install -r requirements.txt
python -m gitpulse.install_scanners     # once
python -m gitpulse
```

Then open <http://127.0.0.1:8000/docs>. `docs/backend.md` and `docs/health.md` explain how it works.

## Use only the risk model

```bash
pip install -r requirements.txt
python -m gitpulse.risk path/to/repository HEAD        # one commit
python -m gitpulse.risk path/to/repository --last 20   # recent commits
```

To also read the code itself with CodeBERT (477 MB download the first time):

```bash
pip install -r requirements-codebert.txt
python -m gitpulse.risk path/to/repository HEAD --codebert
```

From Python (`RiskModel(codebert=True)` for the CodeBERT version):

```python
from gitpulse.risk import RiskModel

result = RiskModel().score_commit("path/to/repository", "HEAD")
result["risk"], result["level"], result["reasons"], result["cautions"]
```

The repository needs its full history. A shallow clone gives wrong author and file history.

## Files

| Path | What it does |
|---|---|
| `gitpulse/features.py` | Measures 13 readable numbers for every commit |
| `gitpulse/risk.py` | Loads the model, scores commits, gives the reasons |
| `gitpulse/code_text.py`, `gitpulse/codebert.py` | Read the changed code and turn it into numbers with CodeBERT |
| `gitpulse/reader.py` | Checks a GitHub link and copies the repository safely |
| `gitpulse/scanner.py` | Runs a scan step by step in the background |
| `gitpulse/project_files.py` | Reads the Java files and finds which use each other |
| `gitpulse/security.py`, `gitpulse/explanations.py` | Run the two scanners and explain findings in plain words |
| `gitpulse/install_scanners.py` | Downloads the scanners |
| `gitpulse/health.py`, `gitpulse/health_settings.toml` | The health formulas and all their numbers |
| `gitpulse/checkup.py`, `gitpulse/reports.py` | Combine the results and shape them for each screen |
| `gitpulse/database.py` | Saves and reads results in SQLite |
| `gitpulse/api.py` | The web addresses the dashboard calls |
| `training/` | Rebuilds the data, trains the models, runs the CodeBERT comparison |
| `models/risk_model.joblib` | The default model: Gradient Boosting on readable numbers |
| `models/risk_model_codebert.joblib` | Random Forest on readable numbers plus CodeBERT |
| `results/metrics.json`, `results/codebert_metrics.json` | The numbers behind `docs/risk-model.md` |
| `docs/backend.md` | Plain-language explanation of the backend |
| `docs/health.md` | Plain-language explanation of the health check, with results |
| `evaluation/check_weights.py` | Tests whether the ranking depends on the exact weights |
| `docs/risk-model.md` | Plain-language explanation of the method and results |

## Train it again

```bash
git clone https://github.com/harsh8398/apachejit
# clone the 15 Apache repositories named in the dataset into clones/ (about 5 GB)
python -m training.build_dataset apachejit/dataset/apachejit_total.csv clones data/commits.csv.gz
python -m training.train data/commits.csv.gz
# optional, about an hour on 4 CPU cores
python -m training.build_code_vectors data/commits.csv.gz clones data/code_vectors.npz
python -m training.compare_codebert data/commits.csv.gz data/code_vectors.npz
```

## Test it

```bash
pip install -r requirements-dev.txt
python -m pytest
```

Tests that need the scanners are skipped until `python -m gitpulse.install_scanners` has run.

## Data credit

Labels and commit ids: Hossein Keshavarz and Meiyappan Nagappan, *ApacheJIT: A Large
Dataset for Just-In-Time Defect Prediction*, 2022,
[doi.org/10.5281/zenodo.5907001](https://doi.org/10.5281/zenodo.5907001), licensed under
[CC BY 4.0](https://creativecommons.org/licenses/by/4.0/). `data/commits.csv.gz` is a changed
version: the features were calculated again, and the three Hadoop repositories were joined.
