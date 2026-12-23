# SPDX-FileCopyrightText: 2026 Michael Resch
# SPDX-License-Identifier: EUPL-1.2

"""setup.sh in a temporary folder, with stubs in place of docker, curl, sudo and sleep."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import tarfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX shell script")

DOCKER = """#!/bin/sh
echo "docker $*" >>"$STUB_LOG"
case "$*" in
  "compose version"|info) exit 0 ;;
  "compose ps -q"*) echo container ;;
  "compose $STUB_FAIL"*) exit 1 ;;
  inspect*) echo "running 0 ${STUB_HEALTH:-healthy}" ;;
esac
"""

CURL = """#!/bin/sh
out=""; url=""; code=""
while [ $# -gt 0 ]; do
  case "$1" in
    -o) out="$2"; shift ;;
    -w) code=1; shift ;;
    -H) shift ;;
    -*) ;;
    *) url="$1" ;;
  esac
  shift
done
[ -z "$code" ] || { printf 200; exit 0; }
case "$url" in
  *raw.githubusercontent.com*/docs/*) exit 22 ;;
  *raw.githubusercontent.com*) cp "$STUB_RELEASE/${url##*/}" "$out" ;;
  *) echo "{}" ;;
esac
"""


@pytest.fixture()
def installation(tmp_path):
    stubs = tmp_path / "bin"
    release = tmp_path / "release"
    folder = tmp_path / "webcam-manager"
    for path in (stubs, release, folder / "data", folder / "backups"):
        path.mkdir(parents=True)
    for name, source in {
        "docker": DOCKER,
        "curl": CURL,
        "sleep": "#!/bin/sh\n",
        "sudo": '#!/bin/sh\necho "sudo $*" >>"$STUB_LOG"\nexit 1\n',
    }.items():
        (stubs / name).write_text(source)
        (stubs / name).chmod(0o755)
    for name in ("setup.sh", "compose.yaml", ".env.example"):
        shutil.copy(ROOT / name, release / name)
    shutil.copy(ROOT / "setup.sh", folder / "setup.sh")
    (folder / "compose.yaml").write_text("services: {} # old\n")
    (folder / "compose.override.yaml").write_text("services: {} # local\n")
    (folder / ".env.example").write_text("WCM_VERSION=1.0.0\n")
    (folder / ".env").write_text("WCM_VERSION=1.0.0\nWCM_SECRET_KEY=example\n")
    (folder / "data" / "wcm.sqlite3").write_text("before")

    def run(*arguments: str, fail: str = "nothing", health: str = "healthy"):
        env = {
            "PATH": f"{stubs}:/usr/bin:/bin",
            "HOME": str(tmp_path),
            "STUB_LOG": str(tmp_path / "log"),
            "STUB_RELEASE": str(release),
            "STUB_FAIL": fail,
            "STUB_HEALTH": health,
        }
        return subprocess.run(
            ["sh", "setup.sh", *arguments, "--yes"],
            cwd=folder,
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )

    return folder, run


def _state(folder: Path) -> tuple[str, str, str]:
    return tuple(  # type: ignore[return-value]
        (folder / name).read_text() for name in (".env", "compose.yaml", ".env.example")
    )


@pytest.mark.parametrize("step", ["config", "pull"])
def test_failed_update_restores_the_previous_state(installation, step):
    folder, run = installation
    before = _state(folder)
    result = run("update", "1.1.0", fail=step)
    assert result.returncode == 1, result.stdout + result.stderr
    assert _state(folder) == before
    assert not list(folder.glob("*before-update")) and not list(folder.glob(".*before-update"))
    # The next attempt is an update again, not "Already on 1.1.0".
    result = run("update", "1.1.0")
    assert result.returncode == 0, result.stdout + result.stderr
    assert "WCM_VERSION=1.1.0" in (folder / ".env").read_text()
    assert len(list(folder.glob("backups/pre-update-v1.0.0-*.tar.gz"))) == 1


@pytest.mark.parametrize("problem", [{"health": "exited"}, {"fail": "up"}])
def test_unhealthy_update_rolls_back(installation, problem):
    folder, run = installation
    before = _state(folder)[:2]
    result = run("update", "1.1.0", **problem)
    assert result.returncode == 1
    assert _state(folder)[:2] == before


def test_backup_is_private_and_contains_the_local_compose_file(installation):
    folder, run = installation
    result = run("backup")
    assert result.returncode == 0, result.stdout + result.stderr
    (archive,) = folder.glob("backups/webcam-manager-*.tar.gz")
    assert stat.S_IMODE(archive.stat().st_mode) == 0o600
    with tarfile.open(archive) as content:
        names = set(content.getnames())
    assert {".env", "compose.yaml", "compose.override.yaml", "data/wcm.sqlite3"} <= names


def test_rollback_restores_the_data(installation):
    folder, run = installation
    before = _state(folder)[:2]
    assert run("update", "1.1.0").returncode == 0
    (folder / "data" / "wcm.sqlite3").write_text("after")
    # The question of "rollback" has the default "no": --yes does not confirm it.
    result = run("rollback")
    assert "Cancelled" in result.stdout
    assert (folder / "data" / "wcm.sqlite3").read_text() == "after"

    result = run("update", "1.2.0", health="exited")
    assert result.returncode == 1
    assert (folder / "data" / "wcm.sqlite3").read_text() == "after"
    assert "WCM_VERSION=1.1.0" in (folder / ".env").read_text()
    assert before[0] != (folder / ".env").read_text()


def test_restore_needs_root_for_files_of_another_user(installation):
    """tar as a normal user would silently change the owner of the restored files."""
    folder, run = installation
    archive = folder / "backups" / "pre-update-v0.9.0-20260101-000000.tar.gz"

    def other_owner(info: tarfile.TarInfo) -> tarfile.TarInfo:
        info.uid = info.gid = os.getuid() + 1
        return info

    with tarfile.open(archive, "w:gz") as content:
        for name in (".env", "compose.yaml", "data"):
            content.add(folder / name, name, filter=other_owner)
    script = (folder / "setup.sh").read_text().replace('confirm "Roll back now?" n', "true")
    (folder / "setup.sh").write_text(script)
    result = run("rollback")
    if os.getuid() == 0:
        assert (folder / "data").stat().st_uid == 1
        return
    # The sudo stub refuses: nothing is deleted and nothing is restored with a wrong owner.
    assert result.returncode == 1
    assert (folder / "data" / "wcm.sqlite3").read_text() == "before"
