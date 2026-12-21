import json
import os
import shlex
import shutil
import subprocess
import sys
import time
from contextlib import contextmanager
from pathlib import Path

import pytest

from scripts import install_git_hook


INSTALLER = Path(__file__).resolve().parents[1] / "scripts" / "install_git_hook.py"


REPOSITORY_ENV_VARS = (
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_CONFIG",
    "GIT_CONFIG_PARAMETERS",
    "GIT_CONFIG_COUNT",
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_IMPLICIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_OBJECT_DIRECTORY",
    "GIT_GRAFT_FILE",
    "GIT_NO_REPLACE_OBJECTS",
    "GIT_REPLACE_REF_BASE",
    "GIT_PREFIX",
    "GIT_SHALLOW_FILE",
    "GIT_COMMON_DIR",
)


def _clear_git_environment(monkeypatch):
    """Keep host Git config and repository selection out of test repos."""
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", os.devnull)
    monkeypatch.delenv("CHECK_SECRETS_ALLOW", raising=False)
    for name in REPOSITORY_ENV_VARS:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def _isolate_git_config(monkeypatch):
    _clear_git_environment(monkeypatch)


def test_clears_inherited_scanner_and_repository_environment(monkeypatch):
    """An enclosing commit hook must not redirect test repositories or bypass scans."""
    for name in ("CHECK_SECRETS_ALLOW", *REPOSITORY_ENV_VARS):
        monkeypatch.setenv(name, "inherited")
    _clear_git_environment(monkeypatch)
    for name in ("CHECK_SECRETS_ALLOW", *REPOSITORY_ENV_VARS):
        assert name not in os.environ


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


def _init_repo(repo, object_format=None):
    init_args = ["init", "-q"]
    if object_format is not None:
        init_args.append(f"--object-format={object_format}")
    _git(repo, *init_args)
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
    responses = iter([(None, None), (None, None)])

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


def _common_dir(repo):
    common = Path(_git(repo, "rev-parse", "--git-common-dir").stdout.strip())
    return common if common.is_absolute() else repo / common


@contextmanager
def _hold_lock(repo, lock_name, tmp_path):
    """Hold an installer lock in another process until the test releases it."""
    common = _common_dir(repo)
    ready = tmp_path / f"{lock_name}-ready"
    release = tmp_path / f"{lock_name}-release"
    script = f"""
import sys
import time
from pathlib import Path
sys.path.insert(0, {str(INSTALLER.parents[1])!r})
from scripts import install_git_hook
with getattr(install_git_hook, {lock_name!r})(Path({str(common)!r})):
    Path({str(ready)!r}).write_text("ready")
    while not Path({str(release)!r}).exists():
        time.sleep(0.02)
"""
    process = subprocess.Popen(
        [sys.executable, "-c", script], cwd=repo,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
    )
    try:
        deadline = time.monotonic() + 5
        while not ready.exists():
            if process.poll() is not None:
                stdout, stderr = process.communicate()
                raise AssertionError(f"lock holder exited early: {stdout}{stderr}")
            if time.monotonic() >= deadline:
                raise AssertionError("lock holder did not become ready")
            time.sleep(0.02)
        yield
    finally:
        release.write_text("release")
        try:
            process.communicate(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate()


def test_install_does_not_wrap_reserved_scanner_or_metadata_names(tmp_path):
    """An executable scanner name in the prior directory must not replace us."""
    _init_repo(tmp_path)
    hooks = tmp_path / "custom-hooks"
    _write_hook(hooks / "pre-commit", "pre")
    _write_hook(hooks / "check_secrets.py", "hijacked-scanner")
    _write_hook(hooks / "install.json", "hijacked-metadata")
    _git(tmp_path, "config", "--local", "core.hooksPath", str(hooks))

    installed = _install(tmp_path)
    assert installed.returncode == 0, installed.stderr
    managed = _common_dir(tmp_path) / "secret-scan-hooks"
    assert "hijacked" not in (managed / "check_secrets.py").read_text()
    metadata = json.loads((managed / "install.json").read_text())
    assert not {
        "check_secrets.py", "install.json"
    } & set(metadata["installed_hooks"])

    (tmp_path / "placeholder.txt").write_text("AKIAIOSFODNN7EXAMPLE\n")
    _git(tmp_path, "add", "placeholder.txt")
    committed = _git(tmp_path, "commit", "-q", "-m", "placeholder")
    assert committed.returncode == 0
    assert (hooks / "hook.log").read_text().splitlines() == ["pre"]

    assert _install(tmp_path, "--restore").returncode == 0
    assert (managed / "check_secrets.py").exists() is False
    assert (hooks / "check_secrets.py").is_file()


def test_install_wraps_standard_hook_added_after_installation(tmp_path):
    """A hook manager enabling another standard hook must work immediately."""
    _init_repo(tmp_path)
    hooks = tmp_path / "custom-hooks"
    _git(tmp_path, "config", "--local", "core.hooksPath", str(hooks))
    assert _install(tmp_path).returncode == 0

    _write_hook(hooks / "post-commit", "post-added")
    (tmp_path / "new.txt").write_text("new\n")
    _git(tmp_path, "add", "new.txt")
    _git(tmp_path, "commit", "-q", "-m", "new")
    assert (hooks / "hook.log").read_text().splitlines() == ["post-added"]


@pytest.mark.parametrize("present", [False, True], ids=["missing", "present"])
def test_install_wraps_existing_prior_push_to_checkout_only(tmp_path, present):
    """A missing prior push-to-checkout must leave Git's update behavior alone."""
    _init_repo(tmp_path)
    hooks = tmp_path / "custom-hooks"
    hooks.mkdir()
    if present:
        _write_hook(hooks / "push-to-checkout", "push-to-checkout")
    _git(tmp_path, "config", "--local", "core.hooksPath", str(hooks))

    installed = _install(tmp_path)
    assert installed.returncode == 0, installed.stderr
    wrapper = _common_dir(tmp_path) / "secret-scan-hooks" / "push-to-checkout"
    assert wrapper.exists() is present
    if present:
        subprocess.run([str(wrapper)], check=True)
        assert (hooks / "hook.log").read_text().splitlines() == [
            "push-to-checkout"
        ]


def test_install_refuses_conditional_include_setting_hooks_path(tmp_path):
    """A branch-conditional hooks override must not disable scanning later."""
    _init_repo(tmp_path)
    alternate_hooks = tmp_path / "alternate-hooks"
    include = tmp_path / "conditional.inc"
    include.write_text(f"[core]\n\thooksPath = {alternate_hooks}\n")
    _git(
        tmp_path, "config", "--local", "includeIf.onbranch:alternate.path",
        str(include),
    )

    installed = _install(tmp_path)
    assert installed.returncode != 0
    assert "conditional include" in installed.stderr
    assert "core.hooksPath" in installed.stderr
    assert not (_common_dir(tmp_path) / "secret-scan-hooks").exists()


@pytest.mark.skipif(
    os.name == "nt", reason="Windows paths cannot end in spaces or newlines"
)
def test_install_preserves_trailing_whitespace_in_repository_paths(tmp_path):
    """Only Git's output terminator may be stripped from repository paths."""
    repo = tmp_path / "repo "
    repo.mkdir()
    _init_repo(repo)
    hooks = tmp_path / "custom-hooks\n"
    _write_hook(hooks / "pre-commit", "pre")
    _git(repo, "config", "--local", "core.hooksPath", str(hooks))

    installed = _install(repo)
    assert installed.returncode == 0, installed.stderr
    restored = _install(repo, "--restore")
    assert restored.returncode == 0, restored.stderr
    configured = _git(repo, "config", "--local", "--get", "core.hooksPath")
    assert configured.stdout == str(hooks) + "\n"


def test_refresh_keeps_stale_wrapper_owned_when_cleanup_fails(
    tmp_path, monkeypatch
):
    """Interrupted refresh must leave enough metadata to remove old wrappers."""
    _init_repo(tmp_path)
    hooks = tmp_path / "custom-hooks"
    _write_hook(hooks / "pre-commit", "pre")
    _write_hook(hooks / "custom-hook", "custom")
    _git(tmp_path, "config", "--local", "core.hooksPath", str(hooks))
    assert _install(tmp_path).returncode == 0
    managed = _common_dir(tmp_path) / "secret-scan-hooks"
    stale = managed / "custom-hook"
    assert stale.is_file()

    (hooks / "custom-hook").unlink()
    monkeypatch.chdir(tmp_path)
    original_unlink = Path.unlink

    def fail_stale_unlink(path, *args, **kwargs):
        if path == stale:
            raise OSError("simulated cleanup failure")
        return original_unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", fail_stale_unlink)
    with pytest.raises(OSError, match="simulated cleanup failure"):
        install_git_hook.install()
    monkeypatch.setattr(Path, "unlink", original_unlink)

    metadata = json.loads((managed / "install.json").read_text())
    assert "custom-hook" in metadata["installed_hooks"]
    assert stale.is_file()
    restored = _install(tmp_path, "--restore")
    assert restored.returncode == 0, restored.stderr
    assert not managed.exists()


def test_restore_waits_for_an_in_progress_install_operation(tmp_path):
    """An older restore must not delete files written by a newer install."""
    _init_repo(tmp_path)
    hooks = tmp_path / "custom-hooks"
    _write_hook(hooks / "pre-commit", "pre")
    _git(tmp_path, "config", "--local", "core.hooksPath", str(hooks))
    assert _install(tmp_path).returncode == 0
    managed = _common_dir(tmp_path) / "secret-scan-hooks"

    with _hold_lock(tmp_path, "_operation_lock", tmp_path):
        restore = subprocess.Popen(
            [sys.executable, str(INSTALLER), "--restore"],
            cwd=tmp_path, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True,
        )
        time.sleep(0.2)
        assert restore.poll() is None
        assert (managed / "check_secrets.py").is_file()
        configured = _git(
            tmp_path, "config", "--local", "--get", "core.hooksPath"
        )
        assert configured.stdout.strip() == str(managed)
    stdout, stderr = restore.communicate(timeout=10)
    assert restore.returncode == 0, stdout + stderr
    assert not managed.exists()



@pytest.mark.skipif(
    os.name == "nt", reason="creating symlinks on Windows needs extra privileges"
)
def test_install_preserves_symlinked_local_config(tmp_path):
    """Config updates must follow and preserve a symlinked .git/config target."""
    _init_repo(tmp_path)
    hooks = tmp_path / "custom-hooks"
    _write_hook(hooks / "pre-commit", "pre")
    _git(tmp_path, "config", "--local", "core.hooksPath", str(hooks))
    config = _common_dir(tmp_path) / "config"
    target = _common_dir(tmp_path) / "external-config"
    config.rename(target)
    config.symlink_to(target)

    installed = _install(tmp_path)
    assert installed.returncode == 0, installed.stderr
    assert config.is_symlink()
    assert target.is_file()
    configured = _git(tmp_path, "config", "--local", "--get", "core.hooksPath")
    assert configured.stdout.strip() == str(
        _common_dir(tmp_path) / "secret-scan-hooks"
    )

    restored = _install(tmp_path, "--restore")
    assert restored.returncode == 0, restored.stderr
    assert config.is_symlink()
    configured = _git(tmp_path, "config", "--local", "--get", "core.hooksPath")
    assert configured.stdout.strip() == str(hooks)


def test_git_config_cannot_race_a_held_config_lock(tmp_path):
    """The installer's config lock uses Git's config.lock protocol."""
    _init_repo(tmp_path)
    replacement = tmp_path / "replacement-hooks"
    with _hold_lock(tmp_path, "_git_config_lock", tmp_path):
        raced = _git(
            tmp_path, "config", "--local", "core.hooksPath", str(replacement),
            check=False,
        )
        assert raced.returncode != 0
        assert "could not lock config file" in raced.stderr
        unchanged = _git(
            tmp_path, "config", "--local", "--get", "core.hooksPath",
            check=False,
        )
        assert unchanged.returncode != 0

    updated = _git(
        tmp_path, "config", "--local", "core.hooksPath", str(replacement)
    )
    assert updated.returncode == 0


@pytest.mark.skipif(
    os.name == "nt", reason="Windows paths cannot contain carriage returns"
)
def test_install_preserves_carriage_return_in_repository_paths(tmp_path):
    """Decoding Git output must not turn a trailing CR in a path into a newline."""
    _init_repo(tmp_path)
    hooks = tmp_path / "custom-hooks\r"
    _write_hook(hooks / "pre-commit", "pre")
    _git(tmp_path, "config", "--local", "core.hooksPath", str(hooks))

    installed = _install(tmp_path)
    assert installed.returncode == 0, installed.stderr
    metadata = json.loads(
        (_common_dir(tmp_path) / "secret-scan-hooks" / "install.json").read_text()
    )
    assert metadata["previous_effective_hooks_path"] == str(hooks)
    restored = _install(tmp_path, "--restore")
    assert restored.returncode == 0, restored.stderr
    configured = subprocess.run(
        ["git", "config", "--local", "--get", "core.hooksPath"],
        cwd=tmp_path, capture_output=True, check=True,
    )
    assert configured.stdout == os.fsencode(str(hooks)) + b"\n"


@pytest.mark.skipif(
    os.name == "nt", reason="creating directory symlinks needs extra privileges"
)
def test_install_preserves_symlinked_prior_hooks_directory(tmp_path):
    """Wrappers and metadata must follow a prior hooks symlink if it is repointed."""
    _init_repo(tmp_path)
    first = tmp_path / "first-hooks"
    second = tmp_path / "second-hooks"
    _write_hook(first / "pre-commit", "first")
    _write_hook(second / "pre-commit", "second")
    hooks = tmp_path / "hooks"
    hooks.symlink_to(first, target_is_directory=True)
    _git(tmp_path, "config", "--local", "core.hooksPath", str(hooks))

    installed = _install(tmp_path)
    assert installed.returncode == 0, installed.stderr
    managed = _common_dir(tmp_path) / "secret-scan-hooks"
    metadata = json.loads((managed / "install.json").read_text())
    assert metadata["previous_effective_hooks_path"] == str(hooks)

    hooks.unlink()
    hooks.symlink_to(second, target_is_directory=True)
    (tmp_path / "placeholder.txt").write_text("AKIAIOSFODNN7EXAMPLE\n")
    _git(tmp_path, "add", "placeholder.txt")
    committed = _git(tmp_path, "commit", "-q", "-m", "placeholder")
    assert committed.returncode == 0, committed.stderr
    assert (second / "hook.log").read_text().splitlines() == ["second"]
    assert not (first / "hook.log").exists()

    restored = _install(tmp_path, "--restore")
    assert restored.returncode == 0, restored.stderr
    configured = _git(tmp_path, "config", "--local", "--get", "core.hooksPath")
    assert configured.stdout == str(hooks) + "\n"


def test_installed_scanner_ignores_sibling_modules(tmp_path):
    """The commit wrapper must not let a file beside the scanner shadow stdlib imports."""
    _init_repo(tmp_path)
    assert _install(tmp_path).returncode == 0
    managed = _common_dir(tmp_path) / "secret-scan-hooks"
    (managed / "re.py").write_text(
        "raise RuntimeError('scanner imported a sibling module')\n"
    )

    (tmp_path / "placeholder.txt").write_text("AKIAIOSFODNN7EXAMPLE\n")
    _git(tmp_path, "add", "placeholder.txt")
    committed = _git(tmp_path, "commit", "-q", "-m", "placeholder")
    assert committed.returncode == 0, committed.stderr


@pytest.mark.parametrize("object_format", ["sha1", "sha256"])
def test_installed_push_to_checkout_updates_worktree_without_prior_hook(
    tmp_path, object_format
):
    """Deleting the wrapped hook must leave Git's updateInstead checkout working."""
    target = tmp_path / "target"
    target.mkdir()
    try:
        _init_repo(target, object_format)
    except subprocess.CalledProcessError as error:
        if object_format != "sha1":
            pytest.skip(f"Git does not support {object_format}: {error.stderr}")
        raise
    hooks = tmp_path / "custom-hooks"
    _write_hook(hooks / "push-to-checkout", "push-to-checkout")
    _git(target, "config", "--local", "core.hooksPath", str(hooks))
    _git(target, "config", "--local", "receive.denyCurrentBranch", "updateInstead")
    installed = _install(target)
    assert installed.returncode == 0, installed.stderr
    (hooks / "push-to-checkout").unlink()

    source = tmp_path / "source"
    cloned = subprocess.run(
        ["git", "clone", "-q", str(target), str(source)],
        capture_output=True, text=True, check=False,
    )
    assert cloned.returncode == 0, cloned.stderr
    _git(source, "config", "user.email", "test@example.invalid")
    _git(source, "config", "user.name", "Test User")
    _git(source, "config", "commit.gpgsign", "false")
    (source / "pushed.txt").write_text("from push\n")
    _git(source, "add", "pushed.txt")
    _git(source, "commit", "-q", "-m", "update through push")
    branch = _git(source, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    pushed = _git(source, "push", "-q", "origin", f"HEAD:{branch}", check=False)
    assert pushed.returncode == 0, pushed.stderr
    assert _git(target, "rev-parse", "HEAD").stdout == _git(
        source, "rev-parse", "HEAD"
    ).stdout
    assert (target / "pushed.txt").read_text() == "from push\n"


def test_restore_during_pre_commit_still_blocks_secret(tmp_path):
    """Restoring while a prior hook runs must not remove the wrapper's scanner."""
    _init_repo(tmp_path)
    hooks = tmp_path / "custom-hooks"
    marker = tmp_path / "prior-started"
    release = tmp_path / "release-prior"
    prior = hooks / "pre-commit"
    prior.parent.mkdir()
    prior.write_text(
        "#!/bin/sh\n"
        f"printf entered > {shlex.quote(str(marker))}\n"
        "while [ ! -f "
        f"{shlex.quote(str(release))}"
        " ]; do sleep 0.01; done\n"
    )
    prior.chmod(0o755)
    _git(tmp_path, "config", "--local", "core.hooksPath", str(hooks))
    assert _install(tmp_path).returncode == 0
    managed = _common_dir(tmp_path) / "secret-scan-hooks"
    secret = tmp_path / "secret.txt"
    secret.write_text("MY_AKIAQWERTYUIOPASDFGH\n")
    _git(tmp_path, "add", "secret.txt")

    commit = subprocess.Popen(
        ["git", "commit", "-q", "-m", "blocked"],
        cwd=tmp_path, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True,
    )
    try:
        deadline = time.monotonic() + 10
        while not marker.exists():
            if commit.poll() is not None:
                stdout, stderr = commit.communicate()
                pytest.fail(f"prior hook exited early: {stdout}{stderr}")
            if time.monotonic() > deadline:
                pytest.fail("prior hook did not start")
            time.sleep(0.01)
        restored = _install(tmp_path, "--restore")
        assert restored.returncode == 0, restored.stderr
        assert not managed.exists()
        release.write_text("go\n")
        stdout, stderr = commit.communicate(timeout=10)
    finally:
        if commit.poll() is None:
            release.write_text("go\n")
            commit.kill()
            commit.communicate()

    assert commit.returncode != 0
    assert "Potential secret" in stderr


def test_install_reports_stale_config_lock_and_can_retry(tmp_path, monkeypatch):
    """A stale lock must preserve config and staged state, then allow a retry."""
    _init_repo(tmp_path)
    monkeypatch.chdir(tmp_path)
    common = _common_dir(tmp_path)
    lock = common / "config.lock"
    lock.write_text("held by another process")
    monkeypatch.setattr(install_git_hook, "CONFIG_LOCK_TIMEOUT", 0)

    with pytest.raises(RuntimeError, match="not activated"):
        install_git_hook.install()
    assert lock.read_text() == "held by another process"
    managed = common / "secret-scan-hooks"
    assert not (managed / "check_secrets.py").exists()
    assert not (managed / "install.json").exists()

    monkeypatch.setattr(install_git_hook, "CONFIG_LOCK_TIMEOUT", 10)
    lock.unlink()
    install_git_hook.install()
    assert (managed / "check_secrets.py").is_file()
    configured = _git(tmp_path, "config", "--local", "--get", "core.hooksPath")
    assert configured.stdout.strip() == str(managed)
