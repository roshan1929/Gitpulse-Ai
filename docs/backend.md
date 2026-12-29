# How the backend works

The backend is the part the user never sees. It takes a GitHub link, does the work, saves the
results, and answers the dashboard's questions.

## Try it

```bash
pip install -r requirements.txt
python -m gitpulse
```

Open <http://127.0.0.1:8000/docs>. FastAPI writes this page from our code, and you can use the API there:

1. Open `POST /api/scans`, press **Try it out**, put in
   `{"url": "https://github.com/apache/commons-csv"}` and press **Execute**. You get a scan number.
2. Open `GET /api/scans/{scan_id}` and enter that number. Repeat until `status` is `done`.
3. Open `GET /api/scans/{scan_id}/commits`, enter the number and choose `sort = risk`.

You need Git installed. Press Ctrl+C to stop the server.

## What happens during a scan

| Step | File | What it does |
|---|---|---|
| Check the link | `gitpulse/reader.py` | Accepts only `https://github.com/owner/name` |
| Copy | `gitpulse/reader.py` | Downloads the history, with size and time limits |
| Measure | `gitpulse/features.py` | Calculates the 13 facts for every commit |
| Score | `gitpulse/risk.py` | Scores the latest 200 commits and gives reasons |
| Check health | see [health.md](health.md) | Security scan, file links and Health Index |
| Save | `gitpulse/database.py` | Writes everything to SQLite |
| Answer | `gitpulse/api.py` | Sends saved results to the dashboard |

`gitpulse/scanner.py` runs these steps in order. The copied project is deleted at the end.

## The API

| Request | Answer |
|---|---|
| `POST /api/scans` with `{"url": "..."}` | `202` and the scan number |
| `GET /api/scans/{id}` | Status, each step, warnings, and how many commits are high, medium, low |
| `GET /api/scans/{id}/commits` | Scored commits. Options: `level`, `sort` (`newest` or `risk`), `page`, `per_page` (up to 200) |
| `GET /api/scans/{id}/commits/{sha}` | One commit with reasons, the 13 facts and changed files |
| `GET /api/scans/{id}/report` | Health Index, where points were lost, totals and warnings |
| `GET /api/scans/{id}/map` | The 60 most important files, their links and all packages. Option: `package` |
| `GET /api/scans/{id}/files/{file_id}` | One file: signals, findings, neighbours and commits |
| `GET /api/scans/{id}/treatment` | What to fix first, with reasons |
| `GET /api/scans/{id}/compare/{old_id}` | What changed since an earlier scan of the same project |

Errors look like `{"detail": "a sentence for the user"}`. `400` means bad input, `404` not found,
and `409` that another scan is running or that this scan has no health report.

A repository that cannot be copied is not an API error. The scan was accepted, so its `status`
becomes `failed` and `error` says why.

## Choosing the model

`readable` (Gradient Boosting) is the default. To use CodeBERT, install
`requirements-codebert.txt`, then either

- send `{"url": "...", "model": "codebert"}` for one scan, or
- set the environment variable `GITPULSE_MODEL=codebert` to make it the default.

Each scan saves which model it used. Do not compare scores from different models.

## The database

It is one file, `var/gitpulse.db`. Set `GITPULSE_DATABASE` to use another place.

| Table | One row is |
|---|---|
| `repositories` | One project |
| `scans` | One check-up of a project |
| `commits` | One scored commit in one scan |
| `commit_files` | One file changed by one commit |
| `files` | One Java file with its four signals, health, exposure and priority |
| `file_links` | One "this file uses that file" link |
| `findings` | One security problem in a file or a library |

`commit_files` stores the file's path and not a `file_id`, because a commit can change files that are
not Java or that no longer exist.

## Decisions an examiner may ask about

**Why does the API answer before the scan is finished?** A scan can take minutes, and a web request
should not stay open that long. So the work runs in a background thread, and the dashboard keeps
asking for the status. This is called polling.

**Why only one scan at a time?** It keeps the program simple and the laptop usable. The database
enforces it with a rule, so two requests at the same moment cannot both get through.

**What if something fails halfway?** All results are saved in one transaction, meaning all or
nothing, so there is never half a report. If the program closes during a scan, that scan is marked
failed.

**How is it safe to open a stranger's project?** We never build or run it. We download only its
history (`--bare`), so its files are not even unpacked. The link is checked, then passed to Git as
plain data and not as part of a typed command. Saved GitHub passwords are not used. Copies over
500 MB, over 5 minutes or over 50,000 commits are refused.

**Why save the model version?** It is a fingerprint of the model file. If the model changes, we can
tell why an older score differs.

## How it is tested

```bash
pip install -r requirements-dev.txt
python -m pytest
```

The tests use a tiny local repository in place of GitHub, so they need no internet. They follow a
link all the way to saved scores and check that these equal the model's own scores. They also try
bad links, an empty project, a slow or huge download, a second scan, and a crash. The download tests
need Linux or macOS.

Real scans before the health check was added, on 28 December 2026, on a 4-core Linux machine with a fast connection:

| Project | Commits in history | Model | Time | High / medium / low |
|---|---|---|---|---|
| apache/commons-csv | 3,368 | readable | 2.5 s | 10 / 51 / 139 |
| apache/commons-lang | 10,450 | readable | 11.1 s | 10 / 110 / 80 |
| google/gson | 2,296 | readable | 2.5 s | 19 / 78 / 103 |
| spring-projects/spring-petclinic | 1,056 | readable | 1.6 s | 9 / 28 / 163 |
| apache/commons-csv | 3,368 | codebert | 32.7 s, with the model download | 6 / 51 / 143 |
| elastic/elasticsearch | | | Refused: over 500 MB | |

These show that the program works. They do not show that the scores are right; that is measured in
`docs/risk-model.md`. A laptop on home internet will be slower.

## Limits

- Public GitHub repositories only.
- Merge commits are not scored.
- Anyone who can open the server can start a scan. It therefore listens only on your own computer.
  Do not put it online like this.
