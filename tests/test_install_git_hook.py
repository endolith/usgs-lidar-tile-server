import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import install_git_hook


INSTALLER = Path(__file__).resolve().parents[1] / "scripts" / "install_git_hook.py"


def _git(repo, *args, check=True, env=None):
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=check,
        env=env,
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
    _write_hook(hooks / "commit-msg", "commit-msg")
    _write_hook(hooks / "post-commit", "post")
    log = hooks / "hook.log"
    _git(tmp_path, "config", "--local", "core.hooksPath", str(hooks))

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
    assert log.read_text().splitlines() == [
        "pre", "pre", "commit-msg", "post",
    ]

    secret.write_text("MY_AKIAQWERTYUIOPASDFGH\n")
    _git(tmp_path, "add", "secret.txt")
    env = dict(os.environ, CHECK_SECRETS_ALLOW="1")
    scoped = _git(
        tmp_path, "commit", "-q", "-m", "documented placeholder", env=env
    )
    assert scoped.returncode == 0
    assert log.read_text().splitlines() == [
        "pre", "pre", "commit-msg", "post", "pre", "commit-msg", "post",
    ]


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
        _git(tmp_path, "config", "--local", "core.hooksPath", str(hooks))

    assert _install(tmp_path).returncode == 0
    assert _git(tmp_path, "config", "--local", "--get", "core.hooksPath").returncode == 0

    restored = _install(tmp_path, "--restore")
    assert restored.returncode == 0, restored.stderr
    configured = _git(
        tmp_path, "config", "--local", "--get", "core.hooksPath", check=False
    )
    if custom:
        assert configured.stdout.strip() == str(hooks)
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
    _git(tmp_path, "config", "--local", "core.hooksPath", str(hooks))

    assert _install(tmp_path).returncode == 0
    assert _install(tmp_path).returncode == 0

    (tmp_path / "placeholder.txt").write_text("AKIAIOSFODNN7EXAMPLE\n")
    _git(tmp_path, "add", "placeholder.txt")
    assert _git(tmp_path, "commit", "-q", "-m", "placeholder").returncode == 0
    assert (hooks / "hook.log").read_text().splitlines() == ["pre"]

    assert _install(tmp_path, "--restore").returncode == 0
    restored = _git(tmp_path, "config", "--local", "--get", "core.hooksPath")
    assert restored.stdout.strip() == str(hooks)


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


def test_install_refuses_relative_hooks_path(tmp_path):
    """A relative path resolves differently in each linked worktree."""
    _init_repo(tmp_path)
    hooks = tmp_path / "custom-hooks"
    _write_hook(hooks / "pre-commit", "pre")
    _git(tmp_path, "config", "--local", "core.hooksPath", "custom-hooks")

    refused = _install(tmp_path)
    assert refused.returncode == 1
    assert "must be absolute" in refused.stderr
    configured = _git(tmp_path, "config", "--local", "--get", "core.hooksPath")
    assert configured.stdout.strip() == "custom-hooks"
    common = Path(_git(tmp_path, "rev-parse", "--git-common-dir").stdout.strip())
    if not common.is_absolute():
        common = tmp_path / common
    assert not (common / "secret-scan-hooks").exists()


def test_install_refuses_worktree_scoped_hooks_override(tmp_path):
    """A worktree override would win over the local setting we are writing."""
    _init_repo(tmp_path)
    _git(tmp_path, "config", "extensions.worktreeConfig", "true")
    hooks = tmp_path / "custom-hooks"
    _git(tmp_path, "config", "--local", "core.hooksPath", str(hooks))
    override = tmp_path / "worktree-hooks"
    _git(tmp_path, "config", "--worktree", "core.hooksPath", str(override))

    refused = _install(tmp_path)
    assert refused.returncode == 1
    assert "worktree-scoped" in refused.stderr
    local = _git(tmp_path, "config", "--local", "--get", "core.hooksPath")
    assert local.stdout.strip() == str(hooks)
    worktree = _git(tmp_path, "config", "--worktree", "--get", "core.hooksPath")
    assert worktree.stdout.strip() == str(override)
    common = Path(_git(tmp_path, "rev-parse", "--git-common-dir").stdout.strip())
    if not common.is_absolute():
        common = tmp_path / common
    assert not (common / "secret-scan-hooks").exists()


def test_restore_refuses_replacement_hooks_configuration(tmp_path):
    """Rollback must not overwrite a later hooks policy that is now active."""
    _init_repo(tmp_path)
    hooks = tmp_path / "custom-hooks"
    _write_hook(hooks / "pre-commit", "pre")
    _git(tmp_path, "config", "--local", "core.hooksPath", str(hooks))
    assert _install(tmp_path).returncode == 0

    replacement = tmp_path / "replacement-hooks"
    replacement.mkdir()
    _git(tmp_path, "config", "--local", "core.hooksPath", str(replacement))

    refused = _install(tmp_path, "--restore")
    assert refused.returncode == 1
    assert "no longer selects" in refused.stderr
    configured = _git(tmp_path, "config", "--local", "--get", "core.hooksPath")
    assert configured.stdout.strip() == str(replacement)
    common = Path(_git(tmp_path, "rev-parse", "--git-common-dir").stdout.strip())
    if not common.is_absolute():
        common = tmp_path / common
    assert (common / "secret-scan-hooks" / "check_secrets.py").is_file()


def test_replace_files_keeps_targets_if_replacement_fails(tmp_path, monkeypatch):
    """Live hooks must not disappear before every replacement is ready."""
    first = tmp_path / "pre-commit"
    second = tmp_path / "install.json"
    first.write_bytes(b"old wrapper")
    second.write_bytes(b"old metadata")

    class RejectingOS:
        fdopen = staticmethod(os.fdopen)
        fsync = staticmethod(os.fsync)

        @staticmethod
        def replace(src, dst):
            raise OSError("simulated replace failure")

    monkeypatch.setattr(install_git_hook, "os", RejectingOS)
    with pytest.raises(OSError, match="simulated replace failure"):
        install_git_hook._replace_files(
            [
                (first, b"new wrapper", 0o755),
                (second, b"new metadata", 0o644),
            ]
        )

    assert first.read_bytes() == b"old wrapper"
    assert second.read_bytes() == b"old metadata"
    assert sorted(tmp_path.iterdir()) == sorted([first, second])


def test_install_fails_unless_effective_hooks_directory_changed(
    tmp_path, monkeypatch
):
    """Reporting success requires Git to select the managed directory."""
    _init_repo(tmp_path)
    monkeypatch.chdir(tmp_path)
    real = install_git_hook._configured_hooks_path
    responses = iter([(None, None)])

    def misleading_configured_path():
        try:
            return next(responses)
        except StopIteration:
            return "local", str(tmp_path / "other-hooks")

    monkeypatch.setattr(
        install_git_hook, "_configured_hooks_path", misleading_configured_path
    )
    with pytest.raises(RuntimeError, match="did not resolve"):
        install_git_hook.install()
    assert real() == ("local", str(
        (tmp_path / ".git" / "secret-scan-hooks").resolve()
    ))
