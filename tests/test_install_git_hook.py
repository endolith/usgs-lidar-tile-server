import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest


INSTALLER = Path(__file__).resolve().parents[1] / "scripts" / "install_git_hook.py"


def _git(repo, *args, check=True):
    return subprocess.run(
        ["git", *args], cwd=repo, capture_output=True, text=True, check=check
    )


def _install(repo, *args):
    return subprocess.run(
        [sys.executable, str(INSTALLER), *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )


def _init_repo(repo):
    _git(repo, "init", "-q")
    _git(repo, "config", "user.email", "test@example.invalid")
    _git(repo, "config", "user.name", "Test User")
    _git(repo, "config", "commit.gpgsign", "false")
    (repo / "base.txt").write_text("base\n")
    _git(repo, "add", "base.txt")
    _git(repo, "commit", "-q", "-m", "initial")


def _write_hook(path, line):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"#!/bin/sh\necho {line} >> {shlex.quote(str(path.parent / 'hook.log'))}\n")
    path.chmod(0o755)


def test_install_preserves_existing_hooks_and_scans_commits(tmp_path):
    """Installation must delegate prior hooks and still block credentials."""
    _init_repo(tmp_path)
    hooks = tmp_path / "custom-hooks"
    _write_hook(hooks / "pre-commit", "pre")
    _write_hook(hooks / "post-commit", "post")
    log = hooks / "hook.log"
    _git(tmp_path, "config", "--local", "core.hooksPath", "custom-hooks")

    installed = _install(tmp_path)
    assert installed.returncode == 0, installed.stderr
    configured = _git(tmp_path, "config", "--local", "--get", "core.hooksPath")
    assert Path(configured.stdout.strip()).is_absolute()

    secret = tmp_path / "secret.txt"
    secret.write_text("MY_AKIAQWERTYUIOPASDFGH\n")
    _git(tmp_path, "add", "secret.txt")
    blocked = _git(tmp_path, "commit", "-q", "-m", "blocked", check=False)
    assert blocked.returncode != 0
    assert "Potential secret" in blocked.stderr
    assert log.read_text().splitlines() == ["pre"]

    secret.write_text("AKIAIOSFODNN7EXAMPLE\n")
    _git(tmp_path, "add", "secret.txt")
    allowed = _git(tmp_path, "commit", "-q", "-m", "placeholder")
    assert allowed.returncode == 0
    assert log.read_text().splitlines() == ["pre", "pre", "post"]


def test_installed_scanner_survives_removing_checkout_scripts(tmp_path):
    """The gate must remain after a branch switch removes tracked scripts."""
    _init_repo(tmp_path)
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    shutil.copy2(INSTALLER.with_name("check_secrets.py"), scripts / "check_secrets.py")
    shutil.copy2(INSTALLER, scripts / "install_git_hook.py")
    _git(tmp_path, "add", "scripts")
    _git(tmp_path, "commit", "-q", "-m", "add scanner")

    installed = subprocess.run(
        [sys.executable, "scripts/install_git_hook.py"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert installed.returncode == 0, installed.stderr

    _git(tmp_path, "checkout", "-q", "-b", "without-scanner")
    _git(tmp_path, "rm", "-r", "-q", "scripts")
    _git(tmp_path, "commit", "-q", "-m", "remove scanner source")

    (tmp_path / "secret.txt").write_text("MY_AKIAQWERTYUIOPASDFGH\n")
    _git(tmp_path, "add", "secret.txt")
    blocked = _git(tmp_path, "commit", "-q", "-m", "blocked", check=False)
    assert blocked.returncode != 0
    assert "Potential secret" in blocked.stderr


@pytest.mark.parametrize("custom", [False, True], ids=["unset", "custom"])
def test_restore_reinstates_previous_local_hooks_path(tmp_path, custom):
    """Restore must reinstate the exact prior setting and remove owned files."""
    _init_repo(tmp_path)
    if custom:
        hooks = tmp_path / "custom-hooks"
        hooks.mkdir()
        prior = hooks / "pre-commit"
        prior.write_text("#!/bin/sh\nexit 0\n")
        prior.chmod(0o755)
        _git(tmp_path, "config", "--local", "core.hooksPath", "custom-hooks")

    assert _install(tmp_path).returncode == 0
    assert _git(tmp_path, "config", "--local", "--get", "core.hooksPath").returncode == 0

    restored = _install(tmp_path, "--restore")
    assert restored.returncode == 0, restored.stderr
    configured = _git(
        tmp_path, "config", "--local", "--get", "core.hooksPath", check=False
    )
    if custom:
        assert configured.stdout.strip() == "custom-hooks"
        assert (tmp_path / "custom-hooks" / "pre-commit").is_file()
    else:
        assert configured.returncode != 0

    common = Path(_git(tmp_path, "rev-parse", "--git-common-dir").stdout.strip())
    if not common.is_absolute():
        common = tmp_path / common
    assert not (common / "secret-scan-hooks").exists()


def test_reinstall_wraps_original_hooks_once(tmp_path):
    """Re-running installation must not chain wrappers or lose the prior value."""
    _init_repo(tmp_path)
    hooks = tmp_path / "custom-hooks"
    _write_hook(hooks / "pre-commit", "pre")
    _git(tmp_path, "config", "--local", "core.hooksPath", "custom-hooks")

    assert _install(tmp_path).returncode == 0
    assert _install(tmp_path).returncode == 0

    (tmp_path / "placeholder.txt").write_text("AKIAIOSFODNN7EXAMPLE\n")
    _git(tmp_path, "add", "placeholder.txt")
    assert _git(tmp_path, "commit", "-q", "-m", "placeholder").returncode == 0
    assert (hooks / "hook.log").read_text().splitlines() == ["pre"]

    assert _install(tmp_path, "--restore").returncode == 0
    restored = _git(tmp_path, "config", "--local", "--get", "core.hooksPath")
    assert restored.stdout.strip() == "custom-hooks"


def test_install_refuses_active_hooks_directory_without_metadata(tmp_path):
    """An unknown directory must not be wrapped into a self-delegating hook."""
    _init_repo(tmp_path)
    common = Path(_git(tmp_path, "rev-parse", "--git-common-dir").stdout.strip())
    if not common.is_absolute():
        common = tmp_path / common
    active = common / "secret-scan-hooks"
    active.mkdir()
    _git(tmp_path, "config", "--local", "core.hooksPath", str(active))

    refused = _install(tmp_path)
    assert refused.returncode == 1
    assert "metadata is missing" in refused.stderr
    configured = _git(tmp_path, "config", "--local", "--get", "core.hooksPath")
    assert configured.stdout.strip() == str(active)
