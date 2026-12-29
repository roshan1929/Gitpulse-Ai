"""Read the Java lines that commits added and removed."""

from __future__ import annotations

import secrets
import subprocess

from gitpulse.features import GitError

MAX_CHARACTERS = 6_000  # far more than CodeBERT reads from each side


def changed_code(repo: str, shas: list[str]) -> dict[str, tuple[str, str]]:
    """Return ``{commit id: (added lines, removed lines)}`` for Java files."""
    marker = secrets.token_hex(16)
    result = subprocess.run(
        ["git", "-C", repo, "-c", "diff.renameLimit=1000", "log", "--no-walk=unsorted",
         "--stdin", "--no-ext-diff", "--no-textconv", "--no-color", "-M", "-p",
         "--unified=0", f"--format={marker}%H", "--", "*.java"],
        input="\n".join(shas).encode(), capture_output=True,
    )
    if result.returncode != 0:
        raise GitError(result.stderr.decode("utf-8", "replace").strip())
    code = {sha: ("", "") for sha in shas}
    for record in result.stdout.decode("utf-8", "replace").split(marker)[1:]:
        sha, _, patch = record.partition("\n")
        code[sha] = _split_patch(patch)
    return code


def _split_patch(patch: str) -> tuple[str, str]:
    added, removed, in_code = [], [], False
    for line in patch.split("\n"):
        if line.startswith("diff --git "):
            in_code = False  # the lines up to the first @@ are file names
        elif line.startswith("@@"):
            in_code = True
        elif in_code and line[1:].strip():
            if line[0] == "+":
                added.append(line[1:].strip())
            elif line[0] == "-":
                removed.append(line[1:].strip())
    return "\n".join(added)[:MAX_CHARACTERS], "\n".join(removed)[:MAX_CHARACTERS]
