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
    "GIT_TEMPLATE_DIR",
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


def test_install_preserves_repository_selection_but_keeps_command_config(tmp_path):
    """Inherited repository selection configures that checkout, not the cwd."""
    cwd_repo = tmp_path / "cwd"
    cwd_repo.mkdir()
    _init_repo(cwd_repo)
    selected = tmp_path / "selected"
    selected.mkdir()
    _init_repo(selected)
    hooks = selected / "custom-hooks"
    _write_hook(hooks / "pre-commit", "selected")
    _git(selected, "config", "--local", "core.hooksPath", str(hooks))
    selected_common = _common_dir(selected)
    env = os.environ.copy()
    env.update({
        "GIT_DIR": str(selected_common),
        "GIT_WORK_TREE": str(selected),
        "GIT_COMMON_DIR": str(selected_common),
        "GIT_INDEX_FILE": str(selected_common / "index"),
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "test.marker",
        "GIT_CONFIG_VALUE_0": "inherited",
    })

    installed = subprocess.run(
        [sys.executable, str(INSTALLER)], cwd=cwd_repo, env=env,
        capture_output=True, text=True, check=False,
    )
    assert installed.returncode == 0, installed.stderr
    managed = selected_common / "secret-scan-hooks"
    assert (managed / "pre-commit").is_file()
    configured = _git(
        selected, "config", "--local", "--get", "core.hooksPath"
    )
    assert configured.stdout.strip() == str(managed)
    cwd_configured = _git(
        cwd_repo, "config", "--local", "--get", "core.hooksPath", check=False
    )
    assert cwd_configured.returncode != 0

    restored = subprocess.run(
        [sys.executable, str(INSTALLER), "--restore"], cwd=cwd_repo, env=env,
        capture_output=True, text=True, check=False,
    )
    assert restored.returncode == 0, restored.stderr
    configured = _git(
        selected, "config", "--local", "--get", "core.hooksPath"
    )
    assert configured.stdout.strip() == str(hooks)

    command_env = {
        **env,
        "GIT_CONFIG_KEY_0": "core.hooksPath",
        "GIT_CONFIG_VALUE_0": str(selected / "command-hooks"),
    }
    rejected = subprocess.run(
        [sys.executable, str(INSTALLER)], cwd=cwd_repo, env=command_env,
        capture_output=True, text=True, check=False,
    )
    assert rejected.returncode == 1
    assert "command-scoped core.hooksPath" in rejected.stderr
    assert not managed.exists()


def test_install_uses_inherited_selection_without_git_entry_in_worktree(tmp_path):
    """Repository-selection variables must work without a discoverable .git."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _init_repo(repo)
    selected = tmp_path / "selected"
    selected.mkdir()
    hooks = tmp_path / "custom-hooks"
    _write_hook(hooks / "pre-commit", "selected")
    _git(repo, "config", "--local", "core.hooksPath", str(hooks))
    common = _common_dir(repo)
    env = os.environ.copy()
    env.update({
        "GIT_DIR": str(common),
        "GIT_WORK_TREE": str(selected),
    })

    installed = _install(selected, env=env)
    assert installed.returncode == 0, installed.stderr
    managed = common / "secret-scan-hooks"
    assert (managed / "pre-commit").is_file()
    configured = _git(repo, "config", "--local", "--get", "core.hooksPath")
    assert configured.stdout.strip() == str(managed)

    restored = _install(selected, "--restore", env=env)
    assert restored.returncode == 0, restored.stderr
    configured = _git(repo, "config", "--local", "--get", "core.hooksPath")
    assert configured.stdout.strip() == str(hooks)


def _state_dir(managed):
    return managed.with_name(install_git_hook.STATE_DIR_NAME)


def _git(repo, *args, check=True, env=None):
    return subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=check,
        env=env,
    )


def _install(repo, *args, env=None):
    return subprocess.run(
        [sys.executable, str(INSTALLER), *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
        env=env,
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


def test_install_refuses_prior_hooks_directory_containing_managed_dirs(tmp_path):
    """A hooks path that contains the managed dirs would break the next hook."""
    _init_repo(tmp_path)
    common = _common_dir(tmp_path)
    _git(tmp_path, "config", "--local", "core.hooksPath", str(common))

    refused = _install(tmp_path)
    assert refused.returncode == 1
    assert "overlaps the managed directory" in refused.stderr
    assert not (common / "secret-scan-hooks").exists()
    assert not (common / "secret-scan-state").exists()
    configured = _git(tmp_path, "config", "--local", "--get", "core.hooksPath")
    assert configured.stdout.strip() == str(common)


def test_install_and_restore_require_git_236(tmp_path, monkeypatch):
    """Git 2.34/2.35 lack worktree -z, so reject them before making changes."""
    _init_repo(tmp_path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(install_git_hook, "_git_version", lambda: (2, 35, 0))

    with pytest.raises(RuntimeError, match=r"2\.36"):
        install_git_hook.install()
    with pytest.raises(RuntimeError, match=r"2\.36"):
        install_git_hook.restore()

    common = _common_dir(tmp_path)
    assert not (common / install_git_hook.INSTALL_DIR_NAME).exists()
    assert not (common / install_git_hook.STATE_DIR_NAME).exists()


@pytest.mark.skipif(
    os.name == "nt",
    reason="backslash is a valid POSIX filename character, not a Windows one",
)
def test_install_rejects_unsupported_prior_helper_name(tmp_path):
    """A helper name that metadata validation rejects must fail before install."""
    _init_repo(tmp_path)
    hooks = tmp_path / "custom-hooks"
    hooks.mkdir()
    (hooks / "helper\\name").write_text("helper\n")
    _git(tmp_path, "config", "--local", "core.hooksPath", str(hooks))

    refused = _install(tmp_path)

    assert refused.returncode == 1
    assert "not supported" in refused.stderr
    common = _common_dir(tmp_path)
    assert not (common / install_git_hook.INSTALL_DIR_NAME).exists()
    assert not (common / install_git_hook.STATE_DIR_NAME).exists()
    configured = _git(tmp_path, "config", "--local", "--get", "core.hooksPath")
    assert configured.stdout.strip() == str(hooks)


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
    assert (common / install_git_hook.STATE_DIR_NAME / "check_secrets.py").is_file()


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
    assert real() == (None, None)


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


def test_install_refuses_case_alias_between_wrapper_and_helper(tmp_path):
    """A differently cased hook name must not replace its wrapper on Windows."""
    _init_repo(tmp_path)
    hooks = tmp_path / "custom-hooks"
    _write_hook(hooks / "PRE-COMMIT", "uppercase")
    _git(tmp_path, "config", "--local", "core.hooksPath", str(hooks))

    refused = _install(tmp_path)
    assert refused.returncode == 1
    assert "case-insensitive" in refused.stderr
    assert not (_common_dir(tmp_path) / "secret-scan-hooks").exists()


def test_refresh_collision_check_rejects_case_alias_with_owned_wrapper(tmp_path):
    """Helper synchronization must reject names aliasing an installed hook."""
    with pytest.raises(RuntimeError, match="case-insensitive"):
        install_git_hook._check_planned_collisions(
            tmp_path, {"PRE-COMMIT"}, {"pre-commit"},
            "synchronise hook helpers",
        )


def test_install_does_not_wrap_reserved_scanner_or_metadata_names(tmp_path):
    """Executable prior policy names must be mirrored rather than replaced."""
    _init_repo(tmp_path)
    hooks = tmp_path / "custom-hooks"
    _write_hook(hooks / "pre-commit", "pre")
    _write_hook(hooks / "check_secrets.py", "hijacked-scanner")
    _write_hook(hooks / "install.json", "hijacked-metadata")
    _write_hook(hooks / "install_git_hook.py", "hijacked-installer")
    _git(tmp_path, "config", "--local", "core.hooksPath", str(hooks))

    installed = _install(tmp_path)
    assert installed.returncode == 0, installed.stderr
    managed = _common_dir(tmp_path) / "secret-scan-hooks"
    assert "hijacked" not in (_state_dir(managed) / "check_secrets.py").read_text()
    assert "hijacked" not in (_state_dir(managed) / "install_git_hook.py").read_text()
    metadata = json.loads((_state_dir(managed) / "install.json").read_text())
    assert not {
        "check_secrets.py", "install.json", "install_git_hook.py"
    } & set(metadata["installed_hooks"])
    assert metadata["mirrored_entries"] == [
        "check_secrets.py", "install.json", "install_git_hook.py",
    ]

    (tmp_path / "placeholder.txt").write_text("AKIAIOSFODNN7EXAMPLE\n")
    _git(tmp_path, "add", "placeholder.txt")
    committed = _git(tmp_path, "commit", "-q", "-m", "placeholder")
    assert committed.returncode == 0
    assert (hooks / "hook.log").read_text().splitlines() == ["pre"]

    assert _install(tmp_path, "--restore").returncode == 0
    assert (_state_dir(managed) / "check_secrets.py").exists() is False
    assert (managed / "check_secrets.py").exists() is False
    for name in ("check_secrets.py", "install.json", "install_git_hook.py"):
        assert (hooks / name).is_file()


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
def test_install_wraps_push_to_checkout_whether_prior_exists(tmp_path, present):
    """A hook manager must be able to add push-to-checkout after installation."""
    _init_repo(tmp_path)
    hooks = tmp_path / "custom-hooks"
    hooks.mkdir()
    if present:
        _write_hook(hooks / "push-to-checkout", "push-to-checkout")
    _git(tmp_path, "config", "--local", "core.hooksPath", str(hooks))

    installed = _install(tmp_path)
    assert installed.returncode == 0, installed.stderr
    wrapper = _common_dir(tmp_path) / "secret-scan-hooks" / "push-to-checkout"
    assert wrapper.is_file()
    if present:
        _git(tmp_path, "hook", "run", "push-to-checkout")
        assert (hooks / "hook.log").read_text().splitlines() == [
            "push-to-checkout"
        ]


def test_install_refuses_linked_worktree_hooks_override(tmp_path):
    """A sibling worktree override would keep bypassing the shared scanner."""
    _init_repo(tmp_path)
    _git(tmp_path, "config", "--local", "extensions.worktreeConfig", "true")
    hooks = tmp_path / "custom-hooks"
    _write_hook(hooks / "pre-commit", "pre")
    _git(tmp_path, "config", "--local", "core.hooksPath", str(hooks))
    linked = tmp_path / "linked"
    _git(
        tmp_path, "worktree", "add", "-q", "-b", "linked-branch", str(linked)
    )
    override = tmp_path / "override-hooks"
    override.mkdir()
    _git(linked, "config", "--worktree", "core.hooksPath", str(override))

    refused = _install(tmp_path)
    assert refused.returncode == 1
    assert "linked worktree" in refused.stderr
    assert "overrides" in refused.stderr
    assert not (_common_dir(tmp_path) / "secret-scan-hooks").exists()


def test_install_refuses_conditional_include_in_linked_worktree(tmp_path):
    """Conditional includes in a sibling worktree config must be inspected."""
    _init_repo(tmp_path)
    _git(tmp_path, "config", "--local", "extensions.worktreeConfig", "true")
    hooks = tmp_path / "custom-hooks"
    _write_hook(hooks / "pre-commit", "pre")
    _git(tmp_path, "config", "--local", "core.hooksPath", str(hooks))
    linked = tmp_path / "linked"
    _git(
        tmp_path, "worktree", "add", "-q", "-b", "linked-branch", str(linked)
    )
    include = tmp_path / "linked-conditional.inc"
    include.write_text(
        f"[core]\n\thooksPath = {tmp_path / 'alternate-hooks'}\n"
    )
    _git(
        linked, "config", "--worktree",
        "includeIf.onbranch:alternate.path", str(include),
    )

    refused = _install(tmp_path)
    assert refused.returncode == 1
    assert "conditional include" in refused.stderr
    assert not (_common_dir(tmp_path) / "secret-scan-hooks").exists()


def test_install_refuses_inaccessible_linked_worktree_with_worktree_config(
    tmp_path,
):
    """An unmounted linked worktree could hide a worktree-scoped override."""
    _init_repo(tmp_path)
    _git(tmp_path, "config", "--local", "extensions.worktreeConfig", "true")
    linked = tmp_path / "linked"
    _git(
        tmp_path, "worktree", "add", "-q", "-b", "linked-branch", str(linked)
    )
    shutil.move(str(linked), str(tmp_path / "unmounted"))

    refused = _install(tmp_path)
    assert refused.returncode == 1
    assert "inaccessible" in refused.stderr
    assert "core.hooksPath" in refused.stderr
    assert not (_common_dir(tmp_path) / "secret-scan-hooks").exists()


def test_restore_refuses_inaccessible_linked_worktree_selection(tmp_path):
    """A missing worktree might still select the managed hooks directory."""
    _init_repo(tmp_path)
    _git(tmp_path, "config", "--local", "extensions.worktreeConfig", "true")
    hooks = tmp_path / "custom-hooks"
    _write_hook(hooks / "pre-commit", "pre")
    _git(tmp_path, "config", "--local", "core.hooksPath", str(hooks))
    assert _install(tmp_path).returncode == 0
    managed = _common_dir(tmp_path) / "secret-scan-hooks"
    linked = tmp_path / "linked"
    _git(
        tmp_path, "worktree", "add", "-q", "-b", "linked-branch", str(linked)
    )
    _git(linked, "config", "--worktree", "core.hooksPath", str(managed))
    shutil.move(str(linked), str(tmp_path / "unmounted"))

    refused = _install(tmp_path, "--restore")
    assert refused.returncode == 1
    assert "inaccessible" in refused.stderr
    assert "refusing to remove" in refused.stderr
    assert (managed / "pre-commit").is_file()
    configured = _git(tmp_path, "config", "--local", "--get", "core.hooksPath")
    assert configured.stdout.strip() == str(managed)


def test_install_refuses_global_conditional_override_in_linked_worktree(
    tmp_path,
):
    """A sibling selected by a global conditional include keeps its policy."""
    _init_repo(tmp_path)
    linked = tmp_path / "linked"
    _git(
        tmp_path, "worktree", "add", "-q", "-b", "linked-branch", str(linked)
    )
    sibling_hooks = tmp_path / "sibling-hooks"
    sibling_hooks.mkdir()
    conditional = tmp_path / "global-conditional.inc"
    conditional.write_text(
        f"[core]\n\thooksPath = {sibling_hooks}\n"
    )
    global_config = tmp_path / "global.gitconfig"
    global_config.write_text(
        "[includeIf \"onbranch:linked-branch\"]\n"
        f"\tpath = {conditional}\n"
    )
    env = os.environ.copy()
    env["GIT_CONFIG_GLOBAL"] = str(global_config)

    installed = _install(tmp_path, env=env)
    assert installed.returncode == 1
    assert "linked worktree" in installed.stderr
    assert "uses a different hooks path" in installed.stderr
    assert not (_common_dir(tmp_path) / "secret-scan-hooks").exists()


def test_failed_activation_restores_direct_hooks_path(tmp_path):
    """A later include must not leave the direct local setting changed."""
    _init_repo(tmp_path)
    direct = tmp_path / "direct-hooks"
    direct.mkdir()
    late = tmp_path / "late-hooks"
    late.mkdir()
    _git(tmp_path, "config", "--local", "core.hooksPath", str(direct))
    include = tmp_path / "late.inc"
    include.write_text(f"[core]\n\thooksPath = {late}\n")
    _git(
        tmp_path, "config", "--local", "--add", "include.path", str(include)
    )

    refused = _install(tmp_path)
    assert refused.returncode == 1
    assert "did not resolve" in refused.stderr
    local = _git(tmp_path, "config", "--local", "--get", "core.hooksPath")
    assert local.stdout.strip() == str(direct)
    effective = _git(tmp_path, "config", "--get", "core.hooksPath")
    assert effective.stdout.strip() == str(late)

    restored = _install(tmp_path, "--restore")
    assert restored.returncode == 0, restored.stderr
    assert not (_common_dir(tmp_path) / "secret-scan-hooks").exists()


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
    _git(tmp_path, "config", "--local", "core.hooksPath", str(hooks))
    assert _install(tmp_path).returncode == 0
    managed = _common_dir(tmp_path) / "secret-scan-hooks"
    stale = managed / "custom-hook"
    stale.write_text("#!/bin/sh\nexit 0\n")
    stale.chmod(0o755)
    metadata_path = _state_dir(managed) / "install.json"
    metadata = json.loads(metadata_path.read_text())
    metadata["installed_hooks"].append("custom-hook")
    metadata_path.write_text(json.dumps(metadata))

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

    metadata = json.loads((_state_dir(managed) / "install.json").read_text())
    assert "custom-hook" in metadata["installed_hooks"]
    assert stale.is_file()
    restored = _install(tmp_path, "--restore")
    assert restored.returncode == 0, restored.stderr
    assert not managed.exists()


def _corrupt_metadata(case, metadata):
    if case == "mirror_parent":
        metadata["mirrored_entries"] = [".."]
    elif case == "hook_traversal":
        metadata["installed_hooks"] = ["../config"]
    elif case == "missing_effective":
        metadata.pop("previous_effective_hooks_path")
    elif case == "wrong_type":
        metadata["installed_hooks"] = "pre-commit"
    else:
        raise AssertionError(case)


@pytest.mark.parametrize(
    "case", ["mirror_parent", "hook_traversal", "missing_effective", "wrong_type"]
)
@pytest.mark.parametrize("action", ["install", "restore"])
def test_malformed_metadata_is_rejected_before_mutation(
    tmp_path, case, action
):
    """Hand-edited ownership metadata must never drive unsafe deletions."""
    _init_repo(tmp_path)
    hooks = tmp_path / "custom-hooks"
    _write_hook(hooks / "pre-commit", "pre")
    _git(tmp_path, "config", "--local", "core.hooksPath", str(hooks))
    assert _install(tmp_path).returncode == 0
    managed = _common_dir(tmp_path) / "secret-scan-hooks"
    metadata_path = _state_dir(managed) / "install.json"
    metadata = json.loads(metadata_path.read_text())
    _corrupt_metadata(case, metadata)
    metadata_path.write_text(json.dumps(metadata))
    config_bytes = (_common_dir(tmp_path) / "config").read_bytes()

    refused = _install(tmp_path, "--restore") if action == "restore" else _install(tmp_path)
    assert refused.returncode == 1
    assert "invalid installation metadata" in refused.stderr
    assert (_common_dir(tmp_path) / "config").read_bytes() == config_bytes
    assert (managed / "pre-commit").is_file()
    assert (_state_dir(managed) / "check_secrets.py").is_file()


def test_wrapper_sync_rejects_malformed_metadata_before_mutation(tmp_path):
    """A delegated wrapper must fail clearly on corrupt ownership metadata."""
    _init_repo(tmp_path)
    hooks = tmp_path / "custom-hooks"
    _write_hook(hooks / "pre-commit", "pre")
    _git(tmp_path, "config", "--local", "core.hooksPath", str(hooks))
    assert _install(tmp_path).returncode == 0
    managed = _common_dir(tmp_path) / "secret-scan-hooks"
    metadata_path = (_state_dir(managed) / "install.json")
    metadata = json.loads(metadata_path.read_text())
    _corrupt_metadata("hook_traversal", metadata)
    metadata_path.write_text(json.dumps(metadata))

    refused = subprocess.run(
        ["git", "hook", "run", "pre-commit"], cwd=tmp_path, input="",
        capture_output=True, text=True, check=False,
    )
    assert refused.returncode != 0
    assert "invalid installation metadata" in refused.stderr
    assert (managed / "pre-commit").is_file()
    assert (_state_dir(managed) / "check_secrets.py").is_file()


@pytest.mark.parametrize("action", ["install", "restore"])
def test_multiple_local_hooks_paths_are_rejected_before_mutation(
    tmp_path, action
):
    """Restore must not collapse several local values to one."""
    _init_repo(tmp_path)
    first = tmp_path / "first-hooks"
    second = tmp_path / "second-hooks"
    first.mkdir()
    second.mkdir()
    if action == "restore":
        _write_hook(first / "pre-commit", "pre")
        _git(tmp_path, "config", "--local", "core.hooksPath", str(first))
        assert _install(tmp_path).returncode == 0
        _git(tmp_path, "config", "--local", "--add", "core.hooksPath", str(second))
    else:
        _git(tmp_path, "config", "--local", "core.hooksPath", str(first))
        _git(tmp_path, "config", "--local", "--add", "core.hooksPath", str(second))
    managed = _common_dir(tmp_path) / "secret-scan-hooks"

    refused = (
        _install(tmp_path, "--restore") if action == "restore"
        else _install(tmp_path)
    )
    assert refused.returncode == 1
    assert "multiple values" in refused.stderr
    values = _git(
        tmp_path, "config", "--local", "--get-all", "core.hooksPath"
    ).stdout.splitlines()
    if action == "restore":
        assert values == [str(managed), str(second)]
        assert (managed / "pre-commit").is_file()
    else:
        assert values == [str(first), str(second)]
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
        assert (_state_dir(managed) / "check_secrets.py").is_file()
        configured = _git(
            tmp_path, "config", "--local", "--get", "core.hooksPath"
        )
        assert configured.stdout.strip() == str(managed)
    stdout, stderr = restore.communicate(timeout=10)
    assert restore.returncode == 0, stdout + stderr
    assert not managed.exists()



def test_restore_holds_config_lock_during_cleanup(tmp_path, monkeypatch):
    """Another Git config writer must not reselect the directory during cleanup."""
    _init_repo(tmp_path)
    hooks = tmp_path / "custom-hooks"
    _write_hook(hooks / "pre-commit", "pre")
    _git(tmp_path, "config", "--local", "core.hooksPath", str(hooks))
    assert _install(tmp_path).returncode == 0
    managed = _common_dir(tmp_path) / "secret-scan-hooks"
    monkeypatch.chdir(tmp_path)
    real_remove = install_git_hook._remove_owned_files
    raced = []

    def remove_after_race(*args):
        raced.append(_git(
            tmp_path, "config", "--local", "core.hooksPath", str(managed),
            check=False,
        ))
        return real_remove(*args)

    monkeypatch.setattr(install_git_hook, "_remove_owned_files", remove_after_race)
    install_git_hook.restore()
    assert len(raced) == 1
    assert raced[0].returncode != 0
    assert "could not lock config file" in raced[0].stderr
    assert not managed.exists()
    configured = _git(tmp_path, "config", "--local", "--get", "core.hooksPath")
    assert configured.stdout.strip() == str(hooks)


def test_restore_refuses_cleanup_if_hooks_path_reselected_before_lock(
    tmp_path, monkeypatch
):
    """A writer in the lock gap must be detected before deleting hook files."""
    _init_repo(tmp_path)
    hooks = tmp_path / "custom-hooks"
    _write_hook(hooks / "pre-commit", "pre")
    _git(tmp_path, "config", "--local", "core.hooksPath", str(hooks))
    assert _install(tmp_path).returncode == 0
    managed = _common_dir(tmp_path) / "secret-scan-hooks"
    monkeypatch.chdir(tmp_path)
    real_lock = install_git_hook._git_config_lock
    calls = 0

    @contextmanager
    def reselect_before_cleanup_lock(common):
        nonlocal calls
        calls += 1
        if calls == 2:
            changed = _git(
                tmp_path, "config", "--local", "core.hooksPath", str(managed),
                check=False,
            )
            assert changed.returncode == 0, changed.stderr
        with real_lock(common) as lock:
            yield lock

    monkeypatch.setattr(
        install_git_hook, "_git_config_lock", reselect_before_cleanup_lock
    )
    with pytest.raises(RuntimeError, match="still selects"):
        install_git_hook.restore()
    assert (managed / "pre-commit").is_file()
    assert (_state_dir(managed) / "check_secrets.py").is_file()
    configured = _git(tmp_path, "config", "--local", "--get", "core.hooksPath")
    assert configured.stdout.strip() == str(managed)


def test_restore_retry_completes_interrupted_cleanup(tmp_path, monkeypatch):
    """A retry must finish cleanup after config restore was interrupted."""
    _init_repo(tmp_path)
    hooks = tmp_path / "custom-hooks"
    _write_hook(hooks / "pre-commit", "pre")
    _git(tmp_path, "config", "--local", "core.hooksPath", str(hooks))
    assert _install(tmp_path).returncode == 0
    managed = _common_dir(tmp_path) / "secret-scan-hooks"
    monkeypatch.chdir(tmp_path)
    real_lock = install_git_hook._git_config_lock
    calls = 0

    @contextmanager
    def interrupt_after_config_restore(common):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("simulated interruption")
        with real_lock(common) as lock:
            yield lock

    monkeypatch.setattr(
        install_git_hook, "_git_config_lock", interrupt_after_config_restore
    )
    with pytest.raises(RuntimeError, match="simulated interruption"):
        install_git_hook.restore()
    configured = _git(tmp_path, "config", "--local", "--get", "core.hooksPath")
    assert configured.stdout.strip() == str(hooks)
    assert (managed / "pre-commit").is_file()

    monkeypatch.setattr(install_git_hook, "_git_config_lock", real_lock)
    install_git_hook.restore()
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


@pytest.mark.skipif(
    os.name == "nt", reason="creating symlinks on Windows needs extra privileges"
)
def test_install_preserves_symlink_before_parent_reference_in_hooks_path(
    tmp_path,
):
    """Use kernel path resolution for hooksPath containing a symlink and '..'."""
    _init_repo(tmp_path)
    real = tmp_path / "real"
    (real / "nested").mkdir(parents=True)
    (tmp_path / "link").symlink_to(real / "nested")
    physical_hooks = real / "hooks"
    lexical_hooks = tmp_path / "hooks"
    _write_hook(physical_hooks / "pre-commit", "physical")
    _write_hook(lexical_hooks / "pre-commit", "lexical")
    raw_hooks = tmp_path / "link" / ".." / "hooks"
    _git(tmp_path, "config", "--local", "core.hooksPath", str(raw_hooks))

    installed = _install(tmp_path)
    assert installed.returncode == 0, installed.stderr
    managed = _common_dir(tmp_path) / "secret-scan-hooks"
    metadata = json.loads((_state_dir(managed) / "install.json").read_text())
    assert metadata["previous_effective_hooks_path"] == str(raw_hooks)
    ran = subprocess.run(
        [str(managed / "pre-commit")], cwd=tmp_path, input="",
        capture_output=True, text=True, check=False,
    )
    assert ran.returncode == 0, ran.stderr
    assert (physical_hooks / "hook.log").read_text().splitlines() == [
        "physical",
    ]
    assert not (lexical_hooks / "hook.log").exists()

    restored = _install(tmp_path, "--restore")
    assert restored.returncode == 0, restored.stderr
    configured = _git(tmp_path, "config", "--local", "--get", "core.hooksPath")
    assert configured.stdout.strip() == str(raw_hooks)


@pytest.mark.skipif(
    os.name == "nt", reason="creating symlinks on Windows needs extra privileges"
)
def test_install_follows_symlink_before_parent_reference_in_include(tmp_path):
    """Conditional include lookup must follow the kernel rather than '..'."""
    _init_repo(tmp_path)
    common = _common_dir(tmp_path)
    real = common / "real"
    (real / "nested").mkdir(parents=True)
    (common / "link").symlink_to(real / "nested")
    (common / "branch.inc").write_text("[core]\n\tbare = false\n")
    (real / "branch.inc").write_text(
        f"[core]\n\thooksPath = {tmp_path / 'alternate-hooks'}\n"
    )
    _git(
        tmp_path, "config", "--local", "includeIf.onbranch:alternate.path",
        "link/../branch.inc",
    )

    installed = _install(tmp_path)
    assert installed.returncode == 1
    assert "conditional include" in installed.stderr
    assert "core.hooksPath" in installed.stderr
    assert not (common / "secret-scan-hooks").exists()


@pytest.mark.skipif(
    os.name == "nt", reason="creating symlinks on Windows needs extra privileges"
)
@pytest.mark.parametrize(
    "hook_name", ["pre-commit", "commit-msg", "push-to-checkout"]
)
def test_delegated_hooks_keep_prior_hooks_path_lookup(tmp_path, hook_name):
    """Delegated hooks must find prior helpers in the managed hooks directory."""
    _init_repo(tmp_path)
    hooks = tmp_path / "custom-hooks"
    hooks.mkdir()
    marker = hooks / "hook.log"
    (hooks / "common.sh").write_text(
        "test \"$(git config --get test.marker)\" = inherited || exit 9\n"
        f"printf '%s\\n' ok >> {shlex.quote(str(marker))}\n"
    )
    hook = hooks / hook_name
    hook.write_text(
        "#!/bin/sh\n"
        ". \"$(git rev-parse --git-path hooks)/common.sh\"\n"
    )
    hook.chmod(0o755)
    _git(tmp_path, "config", "--local", "core.hooksPath", str(hooks))
    installed = _install(tmp_path)
    assert installed.returncode == 0, installed.stderr
    wrapper = _common_dir(tmp_path) / "secret-scan-hooks" / hook_name
    env = os.environ.copy()
    env.update({
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "test.marker",
        "GIT_CONFIG_VALUE_0": "inherited",
    })

    ran = subprocess.run(
        [str(wrapper), "unused"], cwd=tmp_path, env=env,
        capture_output=True, check=False,
    )
    assert ran.returncode == 0, ran.stderr
    assert marker.read_text().splitlines() == ["ok"]


@pytest.mark.skipif(
    os.name == "nt", reason="POSIX helper mirrors are symlinks"
)
def test_wrapper_mirrors_helper_added_after_installation(tmp_path):
    """A delegated hook must see a helper its manager added after installation."""
    _init_repo(tmp_path)
    hooks = tmp_path / "custom-hooks"
    hooks.mkdir()
    marker = tmp_path / "helper.log"
    pre = hooks / "pre-commit"
    pre.write_text(
        "#!/bin/sh\n"
        ". \"$(git rev-parse --git-path hooks)/common.sh\"\n"
        f"printf '%s\\n' \"$helper_value\" >> {shlex.quote(str(marker))}\n"
    )
    pre.chmod(0o755)
    _git(tmp_path, "config", "--local", "core.hooksPath", str(hooks))
    installed = _install(tmp_path)
    assert installed.returncode == 0, installed.stderr
    managed = _common_dir(tmp_path) / "secret-scan-hooks"
    assert not (managed / "common.sh").exists()

    (hooks / "common.sh").write_text("helper_value=late\n")
    ran = subprocess.run(
        [str(managed / "pre-commit")], cwd=tmp_path, input="",
        capture_output=True, text=True, check=False,
    )
    assert ran.returncode == 0, ran.stderr
    assert (managed / "common.sh").is_symlink()
    assert marker.read_text().splitlines() == ["late"]

    assert _install(tmp_path, "--restore").returncode == 0
    assert not managed.exists()
    assert (hooks / "common.sh").is_file()


@pytest.mark.skipif(
    os.name == "nt", reason="simulates Windows copy path with a POSIX symlink"
)
def test_windows_mirror_staging_reproduces_symlink_helper(tmp_path, monkeypatch):
    """Copying a symlink helper must not leave the mkstemp placeholder."""
    prior = tmp_path / "prior"
    prior.mkdir()
    (prior / "policy.sh").write_text("value=ok\n")
    (prior / "helper").symlink_to("policy.sh")
    managed = tmp_path / "managed"
    managed.mkdir()
    monkeypatch.setattr(install_git_hook, "_is_windows", lambda: True)

    staged = install_git_hook._stage_mirrors(prior, {"helper"}, managed)
    try:
        assert len(staged) == 1
        temp, target = staged[0]
        assert temp.is_symlink()
        assert os.readlink(temp) == "policy.sh"
        assert target == managed / "helper"
    finally:
        install_git_hook._discard_staged(staged)


@pytest.mark.parametrize(
    "hook_name,args",
    [("commit-msg", ["unused"]), ("push-to-checkout", ["HEAD"])],
)
def test_wrapper_skips_mirror_sync_without_executable_prior(
    tmp_path, hook_name, args
):
    """No prior hook reads the mirrors, so wrappers must not pay to sync them."""
    _init_repo(tmp_path)
    hooks = tmp_path / "custom-hooks"
    hooks.mkdir()
    _git(tmp_path, "config", "--local", "core.hooksPath", str(hooks))
    assert _install(tmp_path).returncode == 0
    common = _common_dir(tmp_path)
    state = common / install_git_hook.STATE_DIR_NAME
    (state / install_git_hook.INSTALLER_STATE_NAME).write_text(
        "raise SystemExit(7)\n"
    )

    ran = _git(
        tmp_path, "hook", "run", hook_name, "--", *args, check=False
    )

    assert ran.returncode == 0, ran.stderr


@pytest.mark.skipif(
    os.name == "nt", reason="POSIX helper mirrors are symlinks"
)
@pytest.mark.skipif(
    os.name == "nt",
    reason="backslash is a valid POSIX filename character, not a Windows one",
)
def test_wrapper_sync_rejects_unsupported_helper_without_corrupting_metadata(
    tmp_path):
    """A late helper with a backslash must fail refresh before metadata changes."""
    _init_repo(tmp_path)
    hooks = tmp_path / "custom-hooks"
    _write_hook(hooks / "commit-msg", "prior")
    _git(tmp_path, "config", "--local", "core.hooksPath", str(hooks))
    assert _install(tmp_path).returncode == 0
    managed = _common_dir(tmp_path) / install_git_hook.INSTALL_DIR_NAME
    metadata_path = _state_dir(managed) / install_git_hook.METADATA_NAME
    before = metadata_path.read_text()
    unsupported = hooks / "helper\\name"
    unsupported.write_text("helper\n")

    failed = _git(
        tmp_path, "hook", "run", "commit-msg", "--", "msg", check=False
    )

    assert failed.returncode != 0
    assert "not supported" in failed.stderr
    assert metadata_path.read_text() == before
    unsupported.unlink()
    clean = _git(
        tmp_path, "hook", "run", "commit-msg", "--", "msg", check=False
    )
    assert clean.returncode == 0, clean.stderr


@pytest.mark.skipif(
    os.name == "nt", reason="POSIX helper mirrors are symlinks"
)
def test_wrapper_sync_refreshes_stale_same_name_helper(tmp_path):
    """Equal helper names must not skip content and type refreshes."""
    _init_repo(tmp_path)
    hooks = tmp_path / "custom-hooks"
    hooks.mkdir()
    helper = hooks / "helper"
    helper.write_text("helper_value=first\n")
    marker = tmp_path / "helper.log"
    pre = hooks / "pre-commit"
    pre.write_text(
        "#!/bin/sh\n"
        "hooks=\"$(git rev-parse --git-path hooks)\"\n"
        "if [ -f \"$hooks/helper\" ]; then\n"
        "    . \"$hooks/helper\"\n"
        "else\n"
        "    . \"$hooks/helper/policy.sh\"\n"
        "fi\n"
        f"printf '%s\\n' \"$helper_value\" >> {shlex.quote(str(marker))}\n"
    )
    pre.chmod(0o755)
    _git(tmp_path, "config", "--local", "core.hooksPath", str(hooks))
    installed = _install(tmp_path)
    assert installed.returncode == 0, installed.stderr
    managed = _common_dir(tmp_path) / "secret-scan-hooks"
    managed_helper = managed / "helper"
    assert managed_helper.is_symlink()

    helper.write_text("helper_value=updated\n")
    managed_helper.unlink()
    managed_helper.write_text("helper_value=stale\n")
    ran = subprocess.run(
        [str(managed / "pre-commit")], cwd=tmp_path, input="",
        capture_output=True, text=True, check=False,
    )
    assert ran.returncode == 0, ran.stderr
    assert managed_helper.is_symlink()
    assert marker.read_text().splitlines() == ["updated"]

    helper.unlink()
    helper.mkdir()
    (helper / "policy.sh").write_text("helper_value=directory\n")
    managed_helper.unlink()
    managed_helper.write_text("helper_value=stale-again\n")
    ran = subprocess.run(
        [str(managed / "pre-commit")], cwd=tmp_path, input="",
        capture_output=True, text=True, check=False,
    )
    assert ran.returncode == 0, ran.stderr
    assert managed_helper.is_symlink()
    assert (managed_helper / "policy.sh").is_file()
    assert marker.read_text().splitlines() == ["updated", "directory"]

    assert _install(tmp_path, "--restore").returncode == 0
    assert not managed.exists()
    assert (hooks / "helper" / "policy.sh").is_file()


@pytest.mark.skipif(
    os.name == "nt", reason="creating symlinks on Windows needs extra privileges"
)
def test_install_follows_logical_config_path_for_conditional_includes(tmp_path):
    """Relative includes resolve beside the .git/config symlink, as Git does."""
    _init_repo(tmp_path)
    common = _common_dir(tmp_path)
    external = tmp_path / "external"
    external.mkdir()
    target = external / "config"
    config = common / "config"
    config.rename(target)
    config.symlink_to(target)
    include = common / "conditional.inc"
    include.write_text(
        f"[core]\n\thooksPath = {tmp_path / 'alternate-hooks'}\n"
    )
    _git(
        tmp_path, "config", "--local", "includeIf.onbranch:alternate.path",
        include.name,
    )

    installed = _install(tmp_path)
    assert installed.returncode == 1
    assert "conditional include" in installed.stderr
    assert "core.hooksPath" in installed.stderr
    assert not (common / "secret-scan-hooks").exists()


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
        (_common_dir(tmp_path) / install_git_hook.STATE_DIR_NAME / "install.json").read_text()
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
    os.name == "nt", reason="Windows paths cannot contain arbitrary bytes"
)
def test_install_preserves_non_utf8_prior_hooks_path(tmp_path):
    """Wrapper encoding must preserve filesystem bytes in the prior path."""
    _init_repo(tmp_path)
    hooks = tmp_path / os.fsdecode(b"hooks-\xff")
    hooks.mkdir()
    hook = hooks / "pre-commit"
    hook.write_bytes(b"#!/bin/sh\nexit 0\n")
    hook.chmod(0o755)
    _git(tmp_path, "config", "--local", "core.hooksPath", str(hooks))

    installed = subprocess.run(
        [sys.executable, str(INSTALLER)], cwd=tmp_path,
        capture_output=True, check=False,
    )
    assert installed.returncode == 0, installed.stderr
    common = _common_dir(tmp_path)
    assert (common / "secret-scan-hooks" / "pre-commit").is_file()
    restored = subprocess.run(
        [sys.executable, str(INSTALLER), "--restore"], cwd=tmp_path,
        capture_output=True, check=False,
    )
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
    metadata = json.loads((_state_dir(managed) / "install.json").read_text())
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


def test_installed_push_to_checkout_runs_prior_hook_added_later(tmp_path):
    """A hook manager can add a push-to-checkout policy after installation."""
    target = tmp_path / "target"
    target.mkdir()
    _init_repo(target)
    hooks = tmp_path / "custom-hooks"
    hooks.mkdir()
    _git(target, "config", "--local", "core.hooksPath", str(hooks))
    _git(
        target, "config", "--local", "receive.denyCurrentBranch",
        "updateInstead",
    )
    installed = _install(target)
    assert installed.returncode == 0, installed.stderr
    _write_hook(hooks / "push-to-checkout", "late-policy")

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
    _git(source, "commit", "-q", "-m", "late push policy")
    branch = _git(source, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    pushed = _git(source, "push", "-q", "origin", f"HEAD:{branch}", check=False)
    assert pushed.returncode == 0, pushed.stderr
    assert (hooks / "hook.log").read_text().splitlines() == ["late-policy"]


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
    assert not (_state_dir(managed) / "check_secrets.py").exists()
    assert not (_state_dir(managed) / "install.json").exists()

    monkeypatch.setattr(install_git_hook, "CONFIG_LOCK_TIMEOUT", 10)
    lock.unlink()
    install_git_hook.install()
    assert (_state_dir(managed) / "check_secrets.py").is_file()
    configured = _git(tmp_path, "config", "--local", "--get", "core.hooksPath")
    assert configured.stdout.strip() == str(managed)


def test_delegated_post_commit_cannot_hide_nested_secret_commit(tmp_path):
    """A delegated hook must not bypass scanning through a nested commit."""
    _init_repo(tmp_path)
    hooks = tmp_path / "custom-hooks"
    hooks.mkdir()
    marker = tmp_path / "prior-post-commit-ran"
    post = hooks / "post-commit"
    post.write_text(
        "#!/bin/sh\n"
        "if [ \"$(git rev-list --count HEAD)\" -eq 2 ]; then\n"
        f"    printf '%s\\n' ran > {shlex.quote(str(marker))}\n"
        "    printf '%s\\n' MY_AKIAQWERTYUIOPASDFGH > nested-secret.txt\n"
        "    git add nested-secret.txt\n"
        "    git commit -q -m nested-secret || true\n"
        "fi\n"
    )
    post.chmod(0o755)
    _git(tmp_path, "config", "--local", "core.hooksPath", str(hooks))
    installed = _install(tmp_path)
    assert installed.returncode == 0, installed.stderr

    (tmp_path / "outer.txt").write_text("outer\n")
    _git(tmp_path, "add", "outer.txt")
    committed = _git(tmp_path, "commit", "-q", "-m", "outer", check=False)
    assert committed.returncode == 0, committed.stderr
    assert marker.is_file()
    count = _git(tmp_path, "rev-list", "--count", "HEAD")
    assert count.stdout.strip() == "2"
    hidden = _git(
        tmp_path, "cat-file", "-e", "HEAD:nested-secret.txt", check=False
    )
    assert hidden.returncode != 0


@pytest.mark.skipif(
    os.name == "nt", reason="creating symlinks on Windows needs extra privileges"
)
def test_install_detects_conditional_include_through_symlink_aliases(tmp_path):
    """Every logical alias of a shared include must resolve its own paths."""
    _init_repo(tmp_path)
    common = _common_dir(tmp_path)
    shared = common / "shared.inc"
    shared.write_text(
        "[includeIf \"onbranch:alternate\"]\n\tpath = branch.inc\n"
    )
    (common / "a").mkdir()
    (common / "b").mkdir()
    for alias in (common / "a" / "alias.inc", common / "b" / "alias.inc"):
        alias.symlink_to(shared)
    (common / "a" / "branch.inc").write_text(
        f"[core]\n\thooksPath = {tmp_path / 'alternate-hooks'}\n"
    )
    _git(
        tmp_path, "config", "--local", "--add", "include.path",
        "a/alias.inc",
    )
    _git(
        tmp_path, "config", "--local", "--add", "include.path",
        "b/alias.inc",
    )

    installed = _install(tmp_path)
    assert installed.returncode == 1
    assert "conditional include" in installed.stderr
    assert "core.hooksPath" in installed.stderr
    assert not (common / "secret-scan-hooks").exists()


def test_install_refuses_conditional_include_in_worktree_config(tmp_path):
    """A branch-conditional include in config.worktree must be detected."""
    _init_repo(tmp_path)
    _git(tmp_path, "config", "--local", "extensions.worktreeConfig", "true")
    include = tmp_path / "worktree-conditional.inc"
    include.write_text(
        f"[core]\n\thooksPath = {tmp_path / 'alternate-hooks'}\n"
    )
    _git(
        tmp_path, "config", "--worktree",
        "includeIf.onbranch:alternate.path", str(include),
    )

    installed = _install(tmp_path)
    assert installed.returncode == 1
    assert "conditional include" in installed.stderr
    assert "core.hooksPath" in installed.stderr
    assert not (_common_dir(tmp_path) / "secret-scan-hooks").exists()


def test_install_refuses_unverifiable_include_path_interpolation(tmp_path):
    """Unsupported Git include interpolation must not bypass policy checks."""
    _init_repo(tmp_path)
    _git(
        tmp_path, "config", "--local", "include.path",
        "%(prefix)/conditional.inc",
    )

    installed = _install(tmp_path)
    assert installed.returncode == 1
    assert "interpolation" in installed.stderr
    assert "core.hooksPath" in installed.stderr
    assert not (_common_dir(tmp_path) / "secret-scan-hooks").exists()


def test_install_refuses_unknown_active_directory_collisions(tmp_path):
    """Pre-existing unowned files must not be overwritten by installation."""
    _init_repo(tmp_path)
    hooks = tmp_path / "other-hooks"
    _git(tmp_path, "config", "--local", "core.hooksPath", str(hooks))
    managed = _common_dir(tmp_path) / "secret-scan-hooks"
    managed.mkdir()
    expected = {
        "pre-commit": "unrelated hook\n",
        "check_secrets.py": "unrelated scanner\n",
        "install.json": "unrelated metadata\n",
    }
    for name, content in expected.items():
        (managed / name).write_text(content)

    refused = _install(tmp_path)
    assert refused.returncode == 1
    assert "would overwrite" in refused.stderr
    for name, content in expected.items():
        assert (managed / name).read_text() == content
    configured = _git(tmp_path, "config", "--local", "--get", "core.hooksPath")
    assert configured.stdout.strip() == str(hooks)


@pytest.mark.parametrize("trigger", ["reinstall", "wrapper"])
def test_refresh_rejects_unowned_helper_collision(tmp_path, trigger):
    """Refresh must not overwrite an unowned file when a helper appears."""
    _init_repo(tmp_path)
    hooks = tmp_path / "custom-hooks"
    _write_hook(hooks / "pre-commit", "pre")
    _git(tmp_path, "config", "--local", "core.hooksPath", str(hooks))
    installed = _install(tmp_path)
    assert installed.returncode == 0, installed.stderr
    managed = _common_dir(tmp_path) / "secret-scan-hooks"
    unowned = managed / "helper.sh"
    unowned.write_text("unrelated helper\n")
    added = hooks / "helper.sh"
    added.write_text("#!/bin/sh\nexit 0\n")
    added.chmod(0o755)

    if trigger == "reinstall":
        refused = _install(tmp_path)
        returncode = refused.returncode
        stderr = refused.stderr
    else:
        refused = subprocess.run(
            ["git", "hook", "run", "pre-commit"], cwd=tmp_path, input="",
            capture_output=True, text=True, check=False,
        )
        returncode = refused.returncode
        stderr = refused.stderr
    assert returncode != 0
    assert "would overwrite" in stderr
    assert unowned.read_text() == "unrelated helper\n"
    assert not (hooks / "hook.log").exists()
    metadata = json.loads((_state_dir(managed) / "install.json").read_text())
    assert "helper.sh" not in metadata["mirrored_entries"]
    assert "helper.sh" not in metadata["installed_hooks"]


def test_install_preserves_unrelated_files_in_unowned_managed_directory(tmp_path):
    """Restore must remove owned files without deleting unrelated directory content."""
    _init_repo(tmp_path)
    managed = _common_dir(tmp_path) / "secret-scan-hooks"
    managed.mkdir()
    keep = managed / "keep.txt"
    keep.write_text("keep\n")

    installed = _install(tmp_path)
    assert installed.returncode == 0, installed.stderr
    assert keep.read_text() == "keep\n"
    restored = _install(tmp_path, "--restore")
    assert restored.returncode == 0, restored.stderr
    assert keep.read_text() == "keep\n"
    assert sorted(path.name for path in managed.iterdir()) == ["keep.txt"]


@pytest.mark.skipif(
    os.name == "nt", reason="POSIX helper mirrors are symlinks"
)
def test_install_mirrors_prior_helpers_for_delegated_hooks(tmp_path):
    """Prior hooks must find helpers through the managed hooks directory."""
    _init_repo(tmp_path)
    hooks = tmp_path / "custom-hooks"
    (hooks / "helpers").mkdir(parents=True)
    marker = tmp_path / "helper.log"
    (hooks / "common.sh").write_text("helper_value=ok\n")
    (hooks / "common.sh").chmod(0o755)
    (hooks / "helpers" / "policy.sh").write_text(
        f"printf '%s\\n' \"$helper_value\" >> {shlex.quote(str(marker))}\n"
    )
    pre = hooks / "pre-commit"
    pre.write_text(
        "#!/bin/sh\n"
        ". \"$(git rev-parse --git-path hooks)/common.sh\"\n"
        ". \"$(git rev-parse --git-path hooks)/helpers/policy.sh\"\n"
    )
    pre.chmod(0o755)
    _git(tmp_path, "config", "--local", "core.hooksPath", str(hooks))

    installed = _install(tmp_path)
    assert installed.returncode == 0, installed.stderr
    managed = _common_dir(tmp_path) / "secret-scan-hooks"
    assert (managed / "common.sh").is_symlink()
    assert (managed / "helpers").is_symlink()
    metadata = json.loads((_state_dir(managed) / "install.json").read_text())
    assert metadata["mirrored_entries"] == ["common.sh", "helpers"]
    configured = _git(tmp_path, "config", "--local", "--get", "core.hooksPath")
    assert configured.stdout.strip() == str(managed)
    lookup = _git(tmp_path, "rev-parse", "--git-path", "hooks")
    assert lookup.stdout.strip() == str(managed)

    (tmp_path / "placeholder.txt").write_text("AKIAIOSFODNN7EXAMPLE\n")
    _git(tmp_path, "add", "placeholder.txt")
    committed = _git(tmp_path, "commit", "-q", "-m", "placeholder")
    assert committed.returncode == 0, committed.stderr
    assert marker.read_text().splitlines() == ["ok"]

    restored = _install(tmp_path, "--restore")
    assert restored.returncode == 0, restored.stderr
    assert not managed.exists()
    assert (hooks / "common.sh").read_text() == "helper_value=ok\n"
    assert (hooks / "helpers" / "policy.sh").is_file()
    configured = _git(tmp_path, "config", "--local", "--get", "core.hooksPath")
    assert configured.stdout.strip() == str(hooks)


@pytest.mark.skipif(
    os.name == "nt", reason="POSIX helper mirrors are symlinks"
)
def test_refresh_updates_wrapper_and_mirror_ownership(tmp_path):
    """Executable helpers stay mirrored; standard hooks own wrapper entries."""
    _init_repo(tmp_path)
    hooks = tmp_path / "custom-hooks"
    hooks.mkdir()
    prior_helper = hooks / "helper"
    prior_helper.write_text("#!/bin/sh\nexit 0\n")
    prior_helper.chmod(0o755)
    _write_hook(hooks / "pre-commit", "pre")
    _git(tmp_path, "config", "--local", "core.hooksPath", str(hooks))
    managed = _common_dir(tmp_path) / "secret-scan-hooks"

    assert _install(tmp_path).returncode == 0
    assert (managed / "helper").is_symlink()
    assert (managed / "pre-commit").is_file()
    metadata = json.loads((_state_dir(managed) / "install.json").read_text())
    assert metadata["mirrored_entries"] == ["helper"]
    assert "pre-commit" in metadata["installed_hooks"]
    assert "helper" not in metadata["installed_hooks"]

    prior_helper.chmod(0o644)
    assert _install(tmp_path).returncode == 0
    assert (managed / "helper").is_symlink()
    metadata = json.loads((_state_dir(managed) / "install.json").read_text())
    assert metadata["mirrored_entries"] == ["helper"]
    assert "helper" not in metadata["installed_hooks"]

    prior_helper.unlink()
    prior_helper.mkdir()
    (prior_helper / "policy.sh").write_text("policy\n")
    assert _install(tmp_path).returncode == 0
    assert (managed / "helper").is_symlink()
    assert (managed / "helper" / "policy.sh").read_text() == "policy\n"
    metadata = json.loads((_state_dir(managed) / "install.json").read_text())
    assert metadata["mirrored_entries"] == ["helper"]
    assert "helper" not in metadata["installed_hooks"]

    shutil.rmtree(prior_helper)
    assert _install(tmp_path).returncode == 0
    assert not (managed / "helper").exists()
    assert not (managed / "helper").is_symlink()
    metadata = json.loads((_state_dir(managed) / "install.json").read_text())
    assert metadata["mirrored_entries"] == []
    assert "pre-commit" in metadata["installed_hooks"]
    restored = _install(tmp_path, "--restore")
    assert restored.returncode == 0, restored.stderr
    assert not managed.exists()


def test_restore_checks_linked_worktree_overrides_not_inherited_selection(
    tmp_path,
):
    """Only a linked worktree's own override must block main's restore."""
    _init_repo(tmp_path)
    _git(tmp_path, "config", "--local", "extensions.worktreeConfig", "true")
    hooks = tmp_path / "custom-hooks"
    _write_hook(hooks / "pre-commit", "pre")
    _git(tmp_path, "config", "--local", "core.hooksPath", str(hooks))
    installed = _install(tmp_path)
    assert installed.returncode == 0, installed.stderr
    managed = _common_dir(tmp_path) / "secret-scan-hooks"

    linked = tmp_path / "linked"
    added = _git(
        tmp_path, "worktree", "add", "-q", "-b", "linked-branch", str(linked)
    )
    assert added.returncode == 0, added.stderr
    override = _git(
        linked, "config", "--worktree", "core.hooksPath", str(managed)
    )
    assert override.returncode == 0, override.stderr

    common = _common_dir(tmp_path)
    env = os.environ.copy()
    env.update({
        "GIT_DIR": str(common),
        "GIT_WORK_TREE": str(tmp_path),
        "GIT_COMMON_DIR": str(common),
    })
    refused = _install(tmp_path, "--restore", env=env)
    assert refused.returncode == 1
    assert "worktree" in refused.stderr
    assert "still selects" in refused.stderr
    assert (_state_dir(managed) / "check_secrets.py").is_file()
    local = _git(tmp_path, "config", "--local", "--get", "core.hooksPath")
    assert local.stdout.strip() == str(managed)
    linked_value = _git(
        linked, "config", "--worktree", "--get", "core.hooksPath"
    )
    assert linked_value.stdout.strip() == str(managed)

    unset = _git(
        linked, "config", "--worktree", "--unset", "core.hooksPath"
    )
    assert unset.returncode == 0, unset.stderr
    restored = _install(tmp_path, "--restore", env=env)
    assert restored.returncode == 0, restored.stderr
    assert not managed.exists()
    local = _git(tmp_path, "config", "--local", "--get", "core.hooksPath")
    assert local.stdout.strip() == str(hooks)


@pytest.mark.skipif(
    os.name == "nt", reason="creating symlinks on Windows needs extra privileges"
)
def test_install_rejects_symlinked_state_directory(tmp_path):
    """A relocated state directory breaks wrapper synchronization; refuse it."""
    _init_repo(tmp_path)
    common = _common_dir(tmp_path)
    outside = tmp_path / "outside-state"
    outside.mkdir()
    state_link = common / install_git_hook.STATE_DIR_NAME
    state_link.symlink_to(outside, target_is_directory=True)

    installed = _install(tmp_path)

    assert installed.returncode == 1
    assert "symlink" in installed.stderr
    configured = _git(
        tmp_path, "config", "--local", "--get", "core.hooksPath", check=False
    )
    assert configured.returncode != 0
    assert list(outside.iterdir()) == []
    assert not (common / install_git_hook.INSTALL_DIR_NAME).exists()


@pytest.mark.skipif(
    os.name == "nt", reason="creating symlinks on Windows needs extra privileges"
)
def test_install_rejects_overlapping_managed_directories(tmp_path):
    """A hooks symlink to the state dir would let helpers overwrite internals."""
    _init_repo(tmp_path)
    common = _common_dir(tmp_path)
    state = common / install_git_hook.STATE_DIR_NAME
    state.mkdir()
    hooks_link = common / install_git_hook.INSTALL_DIR_NAME
    hooks_link.symlink_to(state, target_is_directory=True)

    refused = _install(tmp_path)

    assert refused.returncode == 1
    assert "overlap" in refused.stderr
    assert list(state.iterdir()) == []
    configured = _git(
        tmp_path, "config", "--local", "--get", "core.hooksPath", check=False
    )
    assert configured.returncode != 0


def test_restore_rechecks_linked_worktrees_after_cleanup(
    tmp_path, monkeypatch
):
    """A sibling selecting the managed directory during cleanup is reported."""
    _init_repo(tmp_path)
    sibling = tmp_path / "sibling"
    added = _git(tmp_path, "worktree", "add", "-q", str(sibling), check=False)
    assert added.returncode == 0, added.stderr
    _git(tmp_path, "config", "--local", "extensions.worktreeConfig", "true")
    hooks = tmp_path / "custom-hooks"
    _write_hook(hooks / "pre-commit", "pre")
    _git(tmp_path, "config", "--local", "core.hooksPath", str(hooks))
    assert _install(tmp_path).returncode == 0
    managed = _common_dir(tmp_path) / "secret-scan-hooks"
    monkeypatch.chdir(tmp_path)
    real_remove = install_git_hook._remove_owned_files
    raced = []

    def remove_after_sibling_selects(*args):
        raced.append(_git(
            sibling, "config", "--worktree", "core.hooksPath", str(managed),
            check=False,
        ))
        return real_remove(*args)

    monkeypatch.setattr(
        install_git_hook, "_remove_owned_files", remove_after_sibling_selects
    )
    with pytest.raises(RuntimeError, match="after restore cleanup"):
        install_git_hook.restore()
    assert len(raced) == 1
    assert raced[0].returncode == 0, raced[0].stderr
    assert not managed.exists()
    configured = _git(
        sibling, "config", "--show-scope", "--get", "core.hooksPath"
    )
    assert configured.stdout == f"worktree\t{managed}\n"


def test_mirror_rejects_destination_inside_source_tree(tmp_path):
    """Copying a helper must not descend into the managed directory."""
    repo = tmp_path / "repo"
    source = repo / ".git"
    source.mkdir(parents=True)
    managed = source / "secret-scan-hooks"
    managed.mkdir()
    (source / "config").write_text("[core]\n")

    with pytest.raises(RuntimeError, match="overlaps the source tree"):
        install_git_hook._stage_mirrors(repo, {".git"}, managed)


@pytest.mark.skipif(
    os.name == "nt", reason="simulates Windows copy path with POSIX symlinks"
)
def test_windows_mirror_rebases_symlink_escaping_source_tree(
    tmp_path, monkeypatch
):
    """A relative link leaving the mirrored tree must still reach its target."""
    prior = tmp_path / "prior"
    prior.mkdir()
    shared = tmp_path / "shared"
    shared.mkdir()
    policy = shared / "policy.sh"
    policy.write_text("value=ok\n")
    (prior / "helper").symlink_to("../shared/policy.sh")
    managed = tmp_path / "managed"
    managed.mkdir()
    monkeypatch.setattr(install_git_hook, "_is_windows", lambda: True)

    staged = install_git_hook._stage_mirrors(prior, {"helper"}, managed)
    try:
        temp, target = staged[0]
        link_target = os.readlink(temp)
        assert os.path.isabs(link_target)
        assert Path(link_target).resolve() == policy.resolve()
        install_git_hook._commit_staged(staged)
        assert target.is_symlink()
        assert target.resolve() == policy.resolve()
    finally:
        install_git_hook._discard_staged(staged)


@pytest.mark.skipif(
    os.name == "nt", reason="simulates Windows copy path with POSIX symlinks"
)
@pytest.mark.parametrize("hook_name", ["pre-commit", "Pre-Commit"])
def test_windows_mirror_rebases_links_to_standard_hook_names(
    tmp_path, monkeypatch, hook_name
):
    """A helper link to a prior hook must not resolve to the managed wrapper."""
    prior = tmp_path / "prior"
    prior.mkdir()
    hook = prior / hook_name
    hook.write_text("#!/bin/sh\nexit 0\n")
    (prior / "helper").symlink_to(hook_name)
    managed = tmp_path / "managed"
    managed.mkdir()
    monkeypatch.setattr(install_git_hook, "_is_windows", lambda: True)

    staged = install_git_hook._stage_mirrors(prior, {"helper"}, managed)
    try:
        temp, target = staged[0]
        link_target = os.readlink(temp)
        assert os.path.isabs(link_target)
        assert Path(link_target).resolve() == hook.resolve()
    finally:
        install_git_hook._discard_staged(staged)


@pytest.mark.skipif(
    os.name == "nt", reason="simulates Windows copy path with POSIX symlinks"
)
def test_windows_mirror_rebases_nested_links_and_preserves_inner_links(
    tmp_path, monkeypatch
):
    """Directory copies rebase escaping nested links and keep inner links."""
    prior = tmp_path / "prior"
    nested = prior / "helpers" / "nested"
    nested.mkdir(parents=True)
    inner = prior / "helpers" / "policy.sh"
    inner.write_text("value=inner\n")
    (nested / "inner-link").symlink_to("../policy.sh")
    shared = tmp_path / "shared"
    shared.mkdir()
    outside = shared / "policy.sh"
    outside.write_text("value=outer\n")
    (prior / "helpers" / "outer-link").symlink_to("../../shared/policy.sh")
    managed = tmp_path / "managed"
    managed.mkdir()
    monkeypatch.setattr(install_git_hook, "_is_windows", lambda: True)

    staged = install_git_hook._stage_mirrors(prior, {"helpers"}, managed)
    try:
        temp, target = staged[0]
        assert os.readlink(temp / "nested" / "inner-link") == "../policy.sh"
        outer_target = os.readlink(temp / "outer-link")
        assert os.path.isabs(outer_target)
        assert Path(outer_target).resolve() == outside.resolve()
        install_git_hook._commit_staged(staged)
        assert (target / "nested" / "inner-link").resolve() == (
            target / "policy.sh"
        ).resolve()
        assert (target / "outer-link").resolve() == outside.resolve()
    finally:
        install_git_hook._discard_staged(staged)


@pytest.mark.skipif(
    os.name == "nt", reason="simulates Windows copy path with POSIX symlinks"
)
def test_windows_mirror_preserves_directory_symlink_type(
    tmp_path, monkeypatch
):
    """Directory and file symlinks must be recreated with the right type flag."""
    prior = tmp_path / "prior"
    prior.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (prior / "dir-link").symlink_to(outside, target_is_directory=True)
    (prior / "policy.sh").write_text("value=ok\n")
    (prior / "file-link").symlink_to("policy.sh")
    managed = tmp_path / "managed"
    managed.mkdir()
    monkeypatch.setattr(install_git_hook, "_is_windows", lambda: True)
    created = []
    real_symlink = os.symlink

    def record_symlink(source, destination, target_is_directory=False):
        created.append((Path(source), target_is_directory))
        return real_symlink(
            source, destination, target_is_directory=target_is_directory
        )

    monkeypatch.setattr(install_git_hook.os, "symlink", record_symlink)
    staged = install_git_hook._stage_mirrors(
        prior, {"dir-link", "file-link"}, managed
    )
    try:
        flags = {
            source.name: flag for source, flag in created
        }
        assert flags["outside"] is True
        assert flags["policy.sh"] is False
    finally:
        install_git_hook._discard_staged(staged)
