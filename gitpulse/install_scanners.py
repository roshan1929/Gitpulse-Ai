"""Get the security scanners: python -m gitpulse.install_scanners

Semgrep itself comes with requirements.txt. This downloads the other parts into
tools/: OSV-Scanner and Semgrep's Java rules. Both are fixed versions and are
checked against known fingerprints, so everyone in the team runs the same check.

The rules are not stored in our repository because their licence
(https://semgrep.dev/legal/rules-license) limits how they may be passed on.
"""

from __future__ import annotations

import hashlib
import io
import os
import platform
import shutil
import sysconfig
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath

TOOLS = Path(os.environ.get(
    "GITPULSE_TOOLS", Path(__file__).resolve().parent.parent / "tools")).resolve()

OSV_VERSION = "2.8.1"
OSV_FINGERPRINTS = {
    "darwin_amd64": "a4c9f489224ef5e0696fb7bb4d85bacdf24b668107af0c072f91298d68662c45",
    "darwin_arm64": "93c32a5854767fe0d99a5065ee082d9d9f62a20499b3dae2d0d7d21e62d84fe5",
    "linux_amd64": "57f5f728d1d2e5fe74c38e9e900d3ce707316b206360cfc3a798eb997d183b1f",
    "linux_arm64": "883a9bd165b837e92a745ec87d7a307d663420009f553d1a78415a399a7d63fc",
    "windows_amd64": "aa70d283726977941ff7a0f227601f763b359b68d81f24e8514e7fe7b90809af",
    "windows_arm64": "b69ad6146847a06e01047dd1f67512745fd725289b67394235608943f6a087d9",
}
RULES_COMMIT = "bcee624f7732fd29d7fea9a3256a4aa9d3a9bbe3"  # 14 December 2026
RULES_FINGERPRINT = "e0b322b53aba379fd95da9528f0440756ae35cfbb05b7fa2cbf83f61f7108c5c"

ENDING = ".exe" if os.name == "nt" else ""
OSV_SCANNER = TOOLS / f"osv-scanner-{OSV_VERSION}" / f"osv-scanner{ENDING}"
RULES = TOOLS / f"semgrep-rules-{RULES_COMMIT[:12]}"
VULNERABILITIES = TOOLS / "vulnerabilities"  # OSV-Scanner refreshes this list during a scan


def find_semgrep() -> str | None:
    """Prefer the copy that pip installed for this Python over any other on the computer.

    pip puts programs in a different place on Windows, in a virtual environment and in an
    installation for one user only, so we ask Python for those folders.
    """
    folders = (sysconfig.get_path("scripts"),
               sysconfig.get_path("scripts", sysconfig.get_preferred_scheme("user")))
    return shutil.which("semgrep", path=os.pathsep.join(folders)) or shutil.which("semgrep")


def rules_version() -> str:
    return RULES_COMMIT[:12]


def install_osv_scanner() -> None:
    machine = {"x86_64": "amd64", "amd64": "amd64", "aarch64": "arm64", "arm64": "arm64"}.get(
        platform.machine().lower())
    system = f"{platform.system().lower()}_{machine}"
    if system not in OSV_FINGERPRINTS:
        raise SystemExit(f"OSV-Scanner has no version for this computer ({system}).")
    program = _download("https://github.com/google/osv-scanner/releases/download/"
                        f"v{OSV_VERSION}/osv-scanner_{system}{ENDING}")
    _check(program, OSV_FINGERPRINTS[system], "OSV-Scanner")
    OSV_SCANNER.parent.mkdir(parents=True, exist_ok=True)
    OSV_SCANNER.write_bytes(program)
    OSV_SCANNER.chmod(0o755)


def install_rules() -> None:
    archive = zipfile.ZipFile(io.BytesIO(_download(
        f"https://codeload.github.com/semgrep/semgrep-rules/zip/{RULES_COMMIT}")))
    rules = {}
    for name in sorted(archive.namelist()):
        path = PurePosixPath(*PurePosixPath(name).parts[1:])  # without the archive's top folder
        if path.parts[:1] == ("java",) and path.suffix == ".yaml" \
                and not path.name.endswith(".test.yaml"):
            rules[path] = archive.read(name)
    everything = b"".join(str(p).encode() + b"\0" + rules[p] + b"\0" for p in rules)
    _check(everything, RULES_FINGERPRINT, "The rules")
    unfinished = TOOLS / "unfinished-rules"  # renamed at the end, so half a set is never used
    shutil.rmtree(unfinished, ignore_errors=True)
    for path, content in rules.items():
        target = unfinished / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    unfinished.rename(RULES)


def _download(address: str) -> bytes:
    with urllib.request.urlopen(address, timeout=60) as answer:
        return answer.read()


def _check(content: bytes, fingerprint: str, name: str) -> None:
    found = hashlib.sha256(content).hexdigest()
    if found != fingerprint:
        raise SystemExit(f"{name} did not match the expected fingerprint, so it was not installed.\n"
                         f"Expected {fingerprint}\nFound    {found}")


def main() -> None:
    for name, ready, install in (("OSV-Scanner", OSV_SCANNER.is_file, install_osv_scanner),
                                 ("Semgrep's Java rules", RULES.is_dir, install_rules)):
        if ready():
            print(f"{name}: already here")
        else:
            print(f"{name}: downloading...")
            install()
    if find_semgrep() is None:
        print("Semgrep is missing. Run: pip install -r requirements.txt")
        raise SystemExit(1)
    print("The security scanners are ready.")


if __name__ == "__main__":
    main()
