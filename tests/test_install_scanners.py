import os
import sysconfig

import pytest

from gitpulse import install_scanners


def add_semgrep(folder):
    folder.mkdir()
    program = folder / ("semgrep.exe" if os.name == "nt" else "semgrep")
    program.write_text("")
    program.chmod(0o755)
    return str(program)


@pytest.fixture
def folders(tmp_path, monkeypatch):
    """Pretend that pip installs into tmp_path/all or, for one user, tmp_path/user."""
    user = sysconfig.get_preferred_scheme("user")
    monkeypatch.setattr(sysconfig, "get_path", lambda name, scheme=None:
                        str(tmp_path / ("user" if scheme == user else "all")))
    monkeypatch.setenv("PATH", str(tmp_path / "elsewhere"))
    return tmp_path


@pytest.mark.parametrize("place", ["all", "user", "elsewhere"])
def test_semgrep_is_found_wherever_pip_put_it(folders, place):
    program = add_semgrep(folders / place)
    assert install_scanners.find_semgrep() == program


def test_this_pythons_semgrep_comes_first(folders):
    add_semgrep(folders / "elsewhere")
    program = add_semgrep(folders / "all")
    assert install_scanners.find_semgrep() == program


def test_missing_semgrep(folders):
    assert install_scanners.find_semgrep() is None
