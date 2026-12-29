"""Read the Java files and library lists of one version, and find which files use each other.

Files are read straight from Git's storage. The project is never built or run.
"""

from __future__ import annotations

import os
import re
import subprocess
from collections import defaultdict
from dataclasses import dataclass
from pathlib import PurePosixPath

from gitpulse.features import GitError, run_git

MAX_FILE_BYTES = 1_000_000
MAX_TOTAL_BYTES = 200_000_000
MAX_JAVA_FILES = 20_000

LIBRARY_LISTS = {"pom.xml", "gradle.lockfile", "buildscript-gradle.lockfile"}
GRADLE_BUILDS = {"build.gradle", "build.gradle.kts"}
TEST_FOLDERS = {"test", "tests", "androidtest", "integrationtest", "testfixtures"}
TEST_NAME = re.compile(r"(Test|Tests|TestCase|IT)\.java$")
GENERATED_FOLDERS = {"generated", "generated-sources", "generated-src"}
GENERATED_NOTE = re.compile(r"do not (edit|modify)|generated (by|from)\b", re.IGNORECASE)
GENERATED_MARK = re.compile(r"^@(\w+\.)*Generated\b", re.MULTILINE)  # on the class, not on a method
NOT_CLASSES = {"package-info.java", "module-info.java"}

# Comments and text in quotes. The closing mark is optional so that a broken file
# cannot make the search slow.
NOT_CODE = re.compile(
    r'//[^\n]*|/\*.*?(?:\*/|\Z)|"""(?:\\.|[^\\])*?(?:"""|\Z)'
    r'|"(?:\\.|[^"\\\n])*"?|\'(?:\\.|[^\'\\\n])*\'?', re.DOTALL)
PACKAGE = re.compile(r"^\s*package\s+([\w.]+)\s*;", re.MULTILINE)
IMPORT = re.compile(r"\bimport\s+(?:static\s+)?([\w.]+?)(\.\*)?\s*;")
WORD = re.compile(r"[A-Za-z_$][\w$]*")


def _blank(match: re.Match) -> str:
    """Hide a comment or text without moving what comes after it."""
    return " " * len(match[0])


class TooManyFiles(RuntimeError):
    pass


@dataclass
class JavaFile:
    path: str
    package: str
    lines: int
    text: str


@dataclass
class ProjectFiles:
    java: list[JavaFile]
    library_lists: dict[str, bytes]  # path to content
    has_gradle_build: bool
    too_large: int                   # Java files left out because of their size


def is_test(path: str) -> bool:
    """Test code does not run in the finished product, so it is left out."""
    # Inside src/main a package may be called "test" and still be real code.
    before, real_code, _ = path.partition("src/main/")
    folders = (before if real_code else path).lower().split("/")[:-1]
    return bool(TEST_FOLDERS.intersection(folders)) or (
        not real_code and bool(TEST_NAME.search(path)))


def read_project(repo: str, sha: str) -> ProjectFiles:
    java, lists, gradle, too_large = [], [], False, 0
    for path, blob, size in _list_files(repo, sha):
        name = path.rpartition("/")[2]
        gradle = gradle or name in GRADLE_BUILDS
        wanted = java if name.endswith(".java") and name not in NOT_CLASSES \
            and not GENERATED_FOLDERS.intersection(path.lower().split("/")) \
            else lists if name in LIBRARY_LISTS else None
        if wanted is None or is_test(path):
            continue
        if size > MAX_FILE_BYTES:
            too_large += wanted is java
            continue
        wanted.append((path, blob, size))
    if len(java) > MAX_JAVA_FILES or sum(s for _, _, s in java + lists) > MAX_TOTAL_BYTES:
        raise TooManyFiles

    contents = _read_blobs(repo, [blob for _, blob, _ in java + lists])
    files = []
    for (path, _, _), content in zip(java, contents):
        text = content.decode("utf-8", "replace")
        package = PACKAGE.search(NOT_CODE.sub(_blank, text))
        if GENERATED_NOTE.search(text[:package.start(1) if package else 0]) \
                or GENERATED_MARK.search(text):
            continue
        files.append(JavaFile(path, package[1] if package else "", len(text.splitlines()), text))
    return ProjectFiles(
        files, {path: c for (path, _, _), c in zip(lists, contents[len(java):])}, gradle, too_large)


def _list_files(repo: str, sha: str) -> list[tuple[str, str, int]]:
    """Path, content id and size of every normal file. Skips links and submodules."""
    files = []
    for row in run_git(repo, "ls-tree", "-r", "-l", "-z", sha).split(b"\0")[:-1]:
        about, _, path = row.partition(b"\t")
        mode, _, blob, size = about.decode().split()
        if mode.startswith("100"):
            files.append((path.decode("utf-8", "replace"), blob, int(size)))
    return files


def _read_blobs(repo: str, blobs: list[str]) -> list[bytes]:
    result = subprocess.run(["git", "-C", repo, "cat-file", "--batch"],
                            input="".join(b + "\n" for b in blobs).encode(), capture_output=True)
    if result.returncode != 0:
        raise GitError(result.stderr.decode("utf-8", "replace").strip())
    contents, position = [], 0
    for _ in blobs:  # each answer is "id type size", the content, then a new line
        end = result.stdout.index(b"\n", position)
        size = int(result.stdout[position:end].split()[2])
        contents.append(result.stdout[end + 1:end + 1 + size])
        position = end + size + 2
    return contents


def find_links(files: list[JavaFile]) -> set[tuple[str, str]]:
    """Return (user, used) pairs of paths.

    Imports name most of the files. Classes in the same package need no import, and
    "import x.*" does not say which classes, so there we look for the class names.
    """
    packages: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    for f in files:
        packages[f.package][PurePosixPath(f.path).stem].append(f.path)

    def find_class(full_name: str) -> list[str]:
        parts = full_name.split(".")
        for end in range(len(parts), 0, -1):  # a.B.Inner is inside the file of a.B
            package = packages.get(".".join(parts[:end - 1]))
            if package and parts[end - 1] in package:
                return package[parts[end - 1]]
        return []

    links = set()
    for f in files:
        code = NOT_CODE.sub(" ", f.text)
        imports = IMPORT.findall(code)
        used = [find_class(name) for name, star in imports if not star or name not in packages]
        words = set(WORD.findall(IMPORT.sub(" ", code)))
        named = {name.rpartition(".")[2] for name, star in imports if not star}
        for package in {f.package, *(name for name, star in imports if star)}:
            classes = packages.get(package, {})
            used += [classes[w] for w in (words - named) & classes.keys()]
        for paths in used:
            if paths:
                # Modules can repeat a class name; take the one closest to this file.
                nearest = max(paths, key=lambda p: (len(os.path.commonprefix([p, f.path])), p))
                if nearest != f.path:
                    links.add((f.path, nearest))
    return links
