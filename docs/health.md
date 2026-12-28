# How the health check and security scan work

After the commits are scored, GitPulse AI examines the project's files like a doctor: it looks for
infections (security problems), checks how far they could spread, and gives a score from 0 to 100.

## Set it up

```bash
pip install -r requirements.txt
python -m gitpulse.install_scanners     # once: downloads about 60 MB into tools/
python -m gitpulse
```

If a scanner is missing, scans still work. The report then says which check is missing and shows
`incomplete` instead of a verdict.

## What happens

| Step | File | What it does |
|---|---|---|
| Read files | `gitpulse/project_files.py` | Takes the Java files and library lists out of Git. Leaves out tests and generated code |
| Check the code | `gitpulse/security.py` | Runs Semgrep with 123 Java rule files and keeps the security findings |
| Check the libraries | `gitpulse/security.py` | Runs OSV-Scanner on `pom.xml` or `gradle.lockfile` |
| Find links | `gitpulse/project_files.py` | Works out which files use each other |
| Calculate health | `gitpulse/health.py` | The formulas below |
| Combine | `gitpulse/checkup.py` | Puts everything together for saving |
| Shape the answers | `gitpulse/reports.py` | Prepares what each dashboard screen needs |

## File health

Each signal goes from 0 (no concern) to 1 (serious concern).

| Signal | Meaning | Weight |
|---|---|---|
| S, security | Findings combined: high 0.6, medium 0.3, low 0.1 | 40% |
| R, recent risk | Average model score of the file's last 10 scored commits | 30% |
| H, hotspot | How often it changed in a year × its size, each ranked within the project | 20% |
| B, bug history | Commits whose message says "fix" or "bug", divided by 5, at most 1 | 10% |

`File health = 100 × (1 − (0.4 S + 0.3 R + 0.2 H + 0.1 B))`

A file with a high finding never scores above 40.

## Repository Health Index

`Index = 0.7 × average + 0.3 × worst tenth − library points`

Files that many others use count more in the average. A library with a high severity vulnerability
costs 5 points and any other vulnerable library 2, up to 15. From 80 is healthy, from 60 needs
attention, and below 60 is unwell.

**Safety rule:** while any file has a high finding, the index cannot pass 59, so the project is
always called unwell.

## How harm spreads

If B uses A, a problem in A can reach B. The harm halves with every step and stops after three. A
file is `exposed` from 0.15. This shows possible reach. It does not prove that an attacker can use
the path.

We read links from `import` lines. Java needs no import for classes in the same package, so there we
look for the class names in the code. Without this, Apache Commons CSV, which keeps every class in
one package, would have no links at all.

## What to fix first

`Priority = 100 × S × (0.5 + 0.3 × reach + 0.2 × R)`, where reach compares a file with the
furthest-reaching file in the project. Only files with findings get a priority. Vulnerable libraries
and unhealthy files have their own lists.

## Changing the numbers

Every number above is in `gitpulse/health_settings.toml`. Change it and scan again; no code changes.
Each scan saves a formula version made from these numbers, and comparing two scans with different
versions gives a caution instead of a misleading difference.

**Do the exact weights matter?** `python -m evaluation.check_weights SCAN_NUMBER` moves each weight up
and down by a quarter. On the five projects below, at least 9 of the 10 least healthy files stayed
in the list every time, and the index moved by at most 3 points. So the order does not hang on our
exact choice. This does not prove that the weights are right.

## Results on real projects, 28 December 2026

| Project | Java files | Index | Code findings (high / medium / low) | Vulnerable libraries | Time |
|---|---|---|---|---|---|
| apache/commons-csv | 12 | 72.5 | 0 / 0 / 0 | 0 | 11 s |
| google/gson | 117 | 63.0 | 0 / 0 / 0 | 3 | 17 s |
| spring-projects/spring-petclinic | 25 | 72.1 | 0 / 0 / 0 | 1 | 27 s |
| apache/commons-lang | 246 | 76.0 | 0 / 0 / 8 | 0, partly checked | 25 s |
| WebGoat/WebGoat | 497 | 59, limited | 16 / 4 / 28 | 3 | 40 s |

**Why the safety rule exists.** WebGoat is unsafe on purpose, for teaching. Without the rule it got
63.6, slightly more than Gson, because most of its 497 files are fine and the average hid the bad
ones. The cost is that one false alarm marked high also pulls a good project down to 59. The limit
is `high_finding_cap` under `[repository]` in the settings.

## Did it find problems we planted?

`tests/planted/sick` has six code problems and one old library. `clean` is the same code, repaired.

| Planted problem | Found? |
|---|---|
| Text joined into a database query | Yes, high |
| Unsafe XML reader | Yes, high |
| MD5 fingerprint | Yes, medium |
| Old DES encryption | Yes, medium |
| Text joined into a system command | **No** |
| Password written in the code | **No** |
| Log4j 2.14.1, the "Log4Shell" library | Yes, high |

The clean copy gave one false alarm, marked low. So "no findings" never means "secure".

## Decisions an examiner may ask about

**Why use other people's scanners?** They are tested and maintained by specialists. Our work is
combining the results with commit risk and file links.

**How is it safe to scan a stranger's project?** We never build or run it. The scanners get copies of
only the Java files and library lists. We also closed three tricks. A project cannot switch a check
off with its own settings or comments. It cannot make the scanner contact a server of its choice
through `pom.xml`. Odd file names cannot write outside the scan folder. Tests cover these. One
small gap remains: a library published on Maven Central can name other servers in its own list.

**Is private information sent out?** The vulnerability list is downloaded and compared on your
computer. For Maven projects the scanner asks download servers such as Maven Central for library
details, so those servers see the library names.

**Why are some findings one level lower than Semgrep says?** Semgrep marks some rules as low
confidence, meaning they are often false alarms. We lower those by one level.

**Why not show the code or the scanner's message?** They could contain a password. We save the file,
line, a plain explanation and a fix.

## Limits

- Java only. Classes that share a file with another class, or are written with their full name
  instead of an import, can be missed as links.
- Gradle projects without a `gradle.lockfile` do not get a library check, and the report says so.
- When the libraries' own libraries cannot be worked out, only those the project names with a
  version are checked. The report says so. This happened with commons-lang.
- The vulnerability list changes daily, so the same code can lose points tomorrow because of a newly
  published problem.
- The index has not yet been tested against later bug fixes. That is planned for the testing stage.
- The scanners were run on Linux only. They also have Windows and macOS versions.
