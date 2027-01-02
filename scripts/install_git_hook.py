#!/usr/bin/env python3
"""Install the local secret scanner without discarding existing Git hooks.

Git has one effective hooks directory per configuration scope. Setting
core.hooksPath straight to the checkout's .githooks directory therefore hides a
contributor's existing hooks, and switching branches can remove the scanner.
This installer keeps a local copy of the scanner under the repository's Git
directory, wraps executable hooks from the previous directory so they still
run, and records the old configuration so ``--restore`` can put it back.
"""

import argparse
from collections import deque
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unicodedata

try:
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None
try:
    import msvcrt
except ImportError:  # pragma: no cover - POSIX
    msvcrt = None

MARKER_VERSION = 1
INSTALL_DIR_NAME = "secret-scan-hooks"
STATE_DIR_NAME = "secret-scan-state"
LOCK_NAME = "secret-scan-hooks.lock"
METADATA_NAME = "install.json"
SCANNER_NAME = "check_secrets.py"
INSTALLER_STATE_NAME = "install_git_hook.py"
# These names belong to the installer's state directory. In a prior hooks
# directory they may be policy files, so mirror them rather than wrapping them.
PRIOR_POLICY_NAMES = frozenset(
    {METADATA_NAME, SCANNER_NAME, INSTALLER_STATE_NAME}
)
REPOSITORY_ENV_VARS = frozenset({
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_CEILING_DIRECTORIES",
    "GIT_COMMON_DIR",
    "GIT_DIR",
    "GIT_DISCOVERY_ACROSS_FILESYSTEM",
    "GIT_GRAFT_FILE",
    "GIT_IMPLICIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_NAMESPACE",
    "GIT_NO_REPLACE_OBJECTS",
    "GIT_OBJECT_DIRECTORY",
    "GIT_PREFIX",
    "GIT_REPLACE_REF_BASE",
    "GIT_SHALLOW_FILE",
    "GIT_WORK_TREE",
})
CONFIG_LOCK_TIMEOUT = 10.0
MAX_INCLUDE_DEPTH = 10
MIN_GIT_VERSION = (2, 36)

# Git chooses hooks by name. Wrapping standard hooks lets a hook manager enable
# a new check in the previous directory without reinstalling; a missing prior
# hook is then a no-op, or for push-to-checkout the wrapper keeps Git's default
# worktree update.
GIT_HOOK_NAMES = frozenset({
    "applypatch-msg", "pre-applypatch", "post-applypatch", "pre-commit",
    "pre-merge-commit", "prepare-commit-msg", "commit-msg", "post-commit",
    "pre-rebase", "post-checkout", "post-merge", "pre-push", "pre-receive",
    "update", "proc-receive", "post-receive", "post-update",
    "reference-transaction", "push-to-checkout", "pre-auto-gc",
    "post-rewrite", "sendemail-validate", "fsmonitor-watchman",
    "p4-changelist", "p4-prepare-changelist", "p4-post-changelist",
    "p4-pre-submit", "post-index-change",
})
GIT_HOOK_NAMES_CASEFOLDED = frozenset(
    name.casefold() for name in GIT_HOOK_NAMES
)



def _without_output_terminator(output):
    """Drop Git's single trailing LF without trimming path whitespace."""
    return output[:-1] if output.endswith(b"\n") else output


def _git_environment():
    """Remove repository selection that would redirect -C queries elsewhere.

    Git configuration variables (including GIT_CONFIG_COUNT) are intentionally
    preserved. Tests and callers rely on them, and they are not tied to a
    particular working tree.
    """
    return {
        name: value
        for name, value in os.environ.items()
        if name not in REPOSITORY_ENV_VARS
    }


def _is_windows():
    return getattr(os, "name", "") == "nt"


def _git(*args, check=True, input_data=None, clean_repository_env=False):
    env = _git_environment() if clean_repository_env else None
    result = subprocess.run(
        ["git", *args], input=input_data, capture_output=True, check=False,
        env=env,
    )
    if check and result.returncode != 0:
        stderr = result.stderr.decode("utf-8", errors="replace").strip()
        stdout = result.stdout.decode("utf-8", errors="replace").strip()
        message = stderr or stdout
        raise RuntimeError(f"git {' '.join(args)} failed: {message}")
    return result


def _git_at(top, *args, check=True, input_data=None):
    """Query one worktree without letting inherited Git selection redirect it."""
    return _git(
        "-C", str(top), *args, check=check, input_data=input_data,
        clean_repository_env=True,
    )


def _git_version():
    output = _git("--version").stdout.decode("utf-8", errors="replace").strip()
    match = re.match(r"git version (\d+)\.(\d+)", output)
    if match is None:
        raise RuntimeError(f"could not determine Git version from: {output}")
    return int(match.group(1)), int(match.group(2))


def _require_supported_git_version():
    version = _git_version()
    if version < MIN_GIT_VERSION:
        raise RuntimeError(
            f"Git {MIN_GIT_VERSION[0]}.{MIN_GIT_VERSION[1]} or newer is required "
            f"(found {version[0]}.{version[1]}); upgrade Git before installing "
            "or restoring the secret-scan hook"
        )


def _git_path(result):
    return os.fsdecode(_without_output_terminator(result.stdout))


@contextmanager
def _operation_lock(common):
    """Serialize file ownership changes across install and restore.

    Always acquire this before the Git config lock so install and restore
    cannot interleave wrapper cleanup with another installation's ownership.
    """
    lock_path = common / LOCK_NAME
    with lock_path.open("a+b") as lock:
        if fcntl is not None:
            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        elif msvcrt is not None:
            lock.seek(0, os.SEEK_END)
            if lock.tell() == 0:
                lock.write(b"\0")
                lock.flush()
            while True:
                try:
                    lock.seek(0)
                    msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    time.sleep(0.05)
        else:  # pragma: no cover - supported platforms have one of these
            raise RuntimeError("no file locking support available")
        try:
            yield
        finally:
            if fcntl is not None:
                fcntl.flock(lock.fileno(), fcntl.LOCK_UN)
            elif msvcrt is not None:
                lock.seek(0)
                msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


class _GitConfigTransaction:
    """Hold Git's config.lock and turn it into the replacement config file."""

    def __init__(self, lock_path, config_path, fd):
        self.lock_path = lock_path
        self.config_path = config_path
        self._fd = fd
        self._activated = False

    def commit(self, data, mode):
        if self._fd is None:
            raise RuntimeError("Git configuration transaction already committed")
        try:
            with os.fdopen(self._fd, "wb") as handle:
                self._fd = None
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.chmod(self.lock_path, mode)
            os.replace(self.lock_path, self.config_path)
        finally:
            if self._fd is not None:
                os.close(self._fd)
                self._fd = None
        self._activated = True

    def close(self):
        if self._fd is not None:
            os.close(self._fd)
            self._fd = None
        if not self._activated:
            try:
                self.lock_path.unlink()
            except FileNotFoundError:
                pass


def _logical_local_config_path(common):
    """Keep the path Git uses for relative include resolution."""
    return common / "config"


def _local_config_path(common):
    """Resolve a symlinked config so the lock protects Git's actual target."""
    return _logical_local_config_path(common).resolve()


@contextmanager
def _git_config_lock(common):
    """Use Git's config.lock protocol so config writers serialize with us."""
    config_path = _local_config_path(common)
    lock_path = config_path.with_name(config_path.name + ".lock")
    deadline = time.monotonic() + CONFIG_LOCK_TIMEOUT
    while True:
        try:
            fd = os.open(
                lock_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600
            )
            break
        except FileExistsError:
            if time.monotonic() >= deadline:
                raise RuntimeError(
                    f"timed out waiting for Git configuration lock {lock_path}. "
                    "The update was not activated; if no Git process is still "
                    f"running, remove {lock_path} and retry"
                )
            time.sleep(0.05)
    transaction = _GitConfigTransaction(lock_path, config_path, fd)
    try:
        yield transaction
    finally:
        transaction.close()


def _edit_local_config(config_lock, *args, missing_ok=False):
    """Apply one local-config edit while the caller holds config.lock.

    Copying the file lets us use Git's own config parser without it trying to
    acquire config.lock a second time. The result is written into config.lock,
    whose atomic rename to config commits the edit and releases the lock.
    """
    config_path = config_lock.config_path
    original_exists = config_path.exists()
    original = config_path.read_bytes() if original_exists else b""
    mode = config_path.stat().st_mode & 0o7777 if original_exists else 0o600
    fd, temp_name = tempfile.mkstemp(
        prefix=".config.", suffix=".tmp", dir=str(config_path.parent)
    )
    temp = Path(temp_name)
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(original)
            handle.flush()
            os.fsync(handle.fileno())
        result = _git(
            "config", "--file", str(temp), "--no-includes", *args, check=False
        )
        if result.returncode != 0 and not (
            missing_ok and result.returncode == 5
        ):
            stderr = result.stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(stderr or "could not update Git configuration")
        updated = temp.read_bytes()
        config_lock.commit(updated, mode)
    finally:
        try:
            temp.unlink()
        except FileNotFoundError:
            pass


def _set_local_hooks_path(config_lock, value):
    _edit_local_config(
        config_lock, "--replace-all", "core.hooksPath", value
    )


def _unset_local_hooks_path(config_lock):
    _edit_local_config(
        config_lock, "--unset-all", "core.hooksPath", missing_ok=True
    )


def _repo_paths():
    top = Path(
        _git_path(_git("rev-parse", "--show-toplevel"))
    ).resolve()
    common_raw = _git_path(_git("rev-parse", "--git-common-dir"))
    common = Path(common_raw)
    if not common.is_absolute():
        common = Path.cwd() / common
    common = common.resolve()
    return top, common


def _absolute_hook_path(raw, top):
    path = Path(os.path.expanduser(raw))
    if not path.is_absolute():
        path = top / path
    # Do not normalise '..' lexically: with a symlink in the path, the kernel
    # resolves '..' from the symlink target, which can select another file.
    return path


def _resolved_identity(path):
    return path.resolve()


def _parse_configured_hooks_path(result):
    if result.returncode == 1:
        return None, None
    if result.returncode != 0:
        stderr = result.stderr.decode("utf-8", errors="replace").strip()
        stdout = result.stdout.decode("utf-8", errors="replace").strip()
        raise RuntimeError(
            f"could not read core.hooksPath: {stderr or stdout}"
        )
    line = _without_output_terminator(result.stdout)
    scope, separator, value = line.partition(b"\t")
    if not separator:
        raise RuntimeError("unexpected git config --show-scope output")
    return os.fsdecode(scope), os.fsdecode(value)


def _configured_hooks_path():
    return _parse_configured_hooks_path(
        _git("config", "--show-scope", "--get", "core.hooksPath", check=False)
    )


def _configured_hooks_path_at(top):
    return _parse_configured_hooks_path(
        _git_at(
            top, "config", "--show-scope", "--get", "core.hooksPath",
            check=False,
        )
    )


def _effective_hooks_dir(top, configured):
    if configured is not None:
        return _absolute_hook_path(configured, top)
    default = _git_path(
        _git("rev-parse", "--git-path", "hooks")
    )
    return _absolute_hook_path(default, Path.cwd())


def _validated_configured_path(action):
    scope, configured = _configured_hooks_path()
    if scope in {"worktree", "command"}:
        raise RuntimeError(
            f"{scope}-scoped core.hooksPath overrides the repository setting; "
            f"refusing to {action}"
        )
    if configured is not None:
        if not Path(os.path.expanduser(configured)).is_absolute():
            raise RuntimeError(
                "core.hooksPath must be absolute; a relative path resolves "
                f"differently in each worktree, refusing to {action}"
            )
    return scope, configured


def _configuration_snapshot(top, action):
    """Read a consistent hooks policy while the config lock is held."""
    _, configured = _validated_configured_path(action)
    return _local_hooks_path(), _effective_hooks_dir(top, configured)


def _config_entries(config_path):
    result = _git(
        "config", "--file", str(config_path), "--no-includes", "--list",
        "--null", check=False,
    )
    if result.returncode != 0:
        stderr = result.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(
            stderr or f"could not inspect Git configuration {config_path}"
        )
    entries = []
    for record in result.stdout.split(b"\0"):
        if not record:
            continue
        key, separator, value = record.partition(b"\n")
        entries.append((
            os.fsdecode(key),
            os.fsdecode(value) if separator else None,
        ))
    return entries


def _include_target(config_path, raw):
    if raw.startswith("%(prefix)"):
        raise RuntimeError(
            "cannot verify whether include path with %(prefix) interpolation "
            f"can set core.hooksPath: {raw!r}"
        )
    path = Path(os.path.expanduser(raw))
    if not path.is_absolute():
        path = config_path.parent / path
    return path


def _worktree_config_enabled(top):
    result = _git(
        "config", "--local", "--type=bool", "--get",
        "extensions.worktreeConfig", check=False,
    )
    if result.returncode == 1:
        return False
    if result.returncode != 0:
        stderr = result.stderr.decode("utf-8", errors="replace").strip()
        stdout = result.stdout.decode("utf-8", errors="replace").strip()
        raise RuntimeError(
            "could not read extensions.worktreeConfig: "
            f"{stderr or stdout}"
        )
    return _without_output_terminator(result.stdout).strip().lower() == b"true"


def _worktree_config_path(top):
    raw = _git_path(
        _git("rev-parse", "--git-path", "config.worktree")
    )
    return _absolute_hook_path(raw, Path.cwd())


def _worktree_config_path_at(worktree):
    raw = _git_path(
        _git_at(worktree, "rev-parse", "--git-path", "config.worktree")
    )
    return _absolute_hook_path(raw, worktree)


def _conditional_hooks_include(config_path):
    """Find a conditional include chain that can set core.hooksPath."""
    pending = deque([(config_path, False, 0)])
    visited = set()
    while pending:
        path, conditional, depth = pending.popleft()
        state = (path, conditional)
        if state in visited:
            continue
        visited.add(state)
        if not path.is_file():
            continue
        for entry_key, value in _config_entries(path):
            lowered = entry_key.lower()
            if conditional and lowered == "core.hookspath":
                return path
            if value is None:
                continue
            if lowered == "include.path":
                if depth < MAX_INCLUDE_DEPTH:
                    pending.append((
                        _include_target(path, value), conditional, depth + 1
                    ))
            elif lowered.startswith("includeif.") and lowered.endswith(".path"):
                if depth < MAX_INCLUDE_DEPTH:
                    pending.append((
                        _include_target(path, value), True, depth + 1
                    ))
    return None


def _reject_conditional_hooks_includes(config_path, action):
    included = _conditional_hooks_include(config_path)
    if included is None:
        return
    raise RuntimeError(
        f"conditional include {included} can set core.hooksPath; switching "
        f"branches could disable the installed scanner, refusing to {action}"
    )


def _reject_hooks_policy_includes(top, config_path, action):
    _reject_conditional_hooks_includes(config_path, action)
    worktree_config = _worktree_config_enabled(top)
    if worktree_config:
        _reject_conditional_hooks_includes(
            _worktree_config_path(top), action
        )
    siblings = [
        worktree for worktree in _worktree_paths(top)
        if worktree.resolve() != top.resolve()
    ]
    if not siblings:
        return
    _, configured = _configured_hooks_path()
    expected = _resolved_identity(_effective_hooks_dir(top, configured))
    for worktree in siblings:
        if not worktree.is_dir():
            if worktree_config:
                raise RuntimeError(
                    f"linked worktree {worktree} is inaccessible; cannot "
                    f"verify worktree-scoped core.hooksPath overrides; "
                    f"refusing to {action}"
                )
            continue
        if worktree_config:
            _reject_conditional_hooks_includes(
                _worktree_config_path_at(worktree), action
            )
        scope, sibling_configured = _configured_hooks_path_at(worktree)
        if scope == "worktree" and sibling_configured is not None:
            raise RuntimeError(
                f"core.hooksPath in linked worktree {worktree} overrides "
                f"the shared setting; refusing to {action}"
            )
        sibling_effective = _resolved_identity(
            _effective_hooks_dir(worktree, sibling_configured)
        )
        if sibling_effective != expected:
            raise RuntimeError(
                f"linked worktree {worktree} uses a different hooks path "
                f"({sibling_effective}); installing the shared value would "
                f"replace its independent policy; refusing to {action}"
            )


def _selects_directory(raw, top, install_dir):
    return (
        raw is not None
        and _resolved_identity(_absolute_hook_path(raw, top)) == install_dir
    )


def _worktree_paths(top):
    result = _git("worktree", "list", "--porcelain", "-z")
    paths = []
    prefix = b"worktree "
    for record in result.stdout.split(b"\0"):
        if not record.startswith(prefix):
            continue
        path = Path(os.fsdecode(record[len(prefix):]))
        if not path.is_absolute():
            path = top / path
        paths.append(path)
    if not paths:
        raise RuntimeError("git worktree list returned no worktrees")
    return paths


def _worktrees_selecting_directory(top, install_dir):
    selecting = []
    for worktree in _worktree_paths(top):
        if not worktree.is_dir():
            raise RuntimeError(
                f"linked worktree {worktree} is inaccessible; cannot verify "
                "whether it still selects the managed hook directory; "
                "refusing to remove its hook files"
            )
        scope, configured = _configured_hooks_path_at(worktree)
        if _selects_directory(configured, worktree, install_dir):
            selecting.append((worktree, scope))
    return selecting


def _local_hooks_path():
    result = _git(
        "config", "--local", "--null", "--get-all", "core.hooksPath",
        check=False,
    )
    if result.returncode == 1:
        return None
    if result.returncode != 0:
        stderr = result.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(stderr or "could not read core.hooksPath")
    values = result.stdout.split(b"\0")
    if values and values[-1] == b"":
        values.pop()
    if len(values) > 1:
        raise RuntimeError(
            "local core.hooksPath has multiple values; remove extras before "
            "installing or restoring"
        )
    if not values:
        return None
    return os.fsdecode(values[-1])


def _is_safe_owned_name(name):
    return (
        isinstance(name, str)
        and bool(name)
        and name not in (".", "..")
        and not any(character in name for character in ("/", "\\", "\0"))
    )


def _validate_metadata(data):
    if not isinstance(data, dict):
        raise ValueError("metadata must be a JSON object")
    if (
        type(data.get("version")) is not int
        or data["version"] != MARKER_VERSION
    ):
        raise ValueError("unsupported or missing metadata version")
    if "previous_local_hooks_path" not in data:
        raise ValueError("missing previous_local_hooks_path")
    previous_local = data["previous_local_hooks_path"]
    if previous_local is not None and not isinstance(previous_local, str):
        raise ValueError("previous_local_hooks_path must be a string or null")
    previous_effective = data.get("previous_effective_hooks_path")
    if not isinstance(previous_effective, str):
        raise ValueError("previous_effective_hooks_path must be a string")
    for field in ("installed_hooks", "mirrored_entries"):
        entries = data.get(field)
        if not isinstance(entries, list) or not all(
            _is_safe_owned_name(name) for name in entries
        ):
            raise ValueError(
                f"{field} must be a list of plain hook or helper filenames"
            )


def _read_metadata(path):
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as error:
        raise RuntimeError(
            f"cannot read installation metadata {path}: {error}"
        ) from error
    try:
        data = json.loads(text)
        _validate_metadata(data)
    except ValueError as error:
        raise RuntimeError(
            f"invalid installation metadata {path}: {error}"
        ) from error
    return data


def _prior_hook_names():
    """Return Git's hook entrypoints; executable helpers are mirrored instead."""
    return set(GIT_HOOK_NAMES)


def _prior_helper_names(prior_dir, hook_names):
    if not prior_dir.is_dir():
        return set()
    excluded = set(hook_names)
    names = set()
    for entry in prior_dir.iterdir():
        if entry.name in excluded:
            continue
        if not _is_safe_owned_name(entry.name):
            raise RuntimeError(
                f"prior hooks helper name {entry.name!r} is not supported; "
                "rename or move it before installing or synchronising the hook"
            )
        names.add(entry.name)
    return names


def _empty_tree_id(top):
    return _git_path(
        _git("hash-object", "-t", "tree", "--stdin", input_data=b"")
    )


def _wrapper_body(prior_dir, name, state_dir, empty_tree):
    prior = shlex.quote(str(prior_dir / name))
    sync = shlex.quote(str(state_dir / INSTALLER_STATE_NAME))
    sync_command = f'python3 -I {sync} --sync-mirrors || exit 1'
    sync_line = f'{sync_command}\n'
    if name == "pre-commit":
        scanner = shlex.quote(str(state_dir / SCANNER_NAME))
        return f"""#!/bin/sh
# Generated by scripts/install_git_hook.py; rerun it instead of editing.
prior={prior}
scanner={scanner}
{sync_line}scanner_script=$(cat "$scanner") || exit 1
if [ -x "$prior" ]; then
    "$prior" "$@"
    status=$?
    [ "$status" -eq 0 ] || exit "$status"
fi
printf '%s\\n' "$scanner_script" | python3 -I -
"""
    if name == "push-to-checkout":
        return f"""#!/bin/sh
# Generated by scripts/install_git_hook.py; rerun it instead of editing.
prior={prior}
if [ -x "$prior" ]; then
    {sync_command}
    exec "$prior" "$@"
fi
if base=$(git rev-parse --verify -q 'HEAD^{{commit}}'); then
    :
else
    base={shlex.quote(empty_tree)}
fi
git update-index -q --ignore-submodules --refresh &&
git diff-files --quiet --ignore-submodules -- &&
git diff-index --quiet --cached --ignore-submodules "$base" &&
git read-tree -u -m "$1"
"""
    return f"""#!/bin/sh
# Generated by scripts/install_git_hook.py; rerun it instead of editing.
prior={prior}
if [ -x "$prior" ]; then
    {sync_command}
    exec "$prior" "$@"
fi
exit 0
"""


def _stage_files(files):
    staged = []
    try:
        for path, data, mode in files:
            fd, temp_name = tempfile.mkstemp(
                prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
            )
            temp = Path(temp_name)
            staged.append((temp, path))
            with os.fdopen(fd, "wb") as handle:
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            temp.chmod(mode)
    except BaseException:
        for temp, _ in staged:
            try:
                temp.unlink()
            except FileNotFoundError:
                pass
        raise
    return staged


def _trees_overlap(first, second):
    first = first.resolve()
    second = second.resolve()
    for parent, child in ((first, second), (second, first)):
        try:
            child.relative_to(parent)
        except ValueError:
            continue
        return True
    return False


def _mirror_link_target(source_link, mirror_root):
    raw = os.readlink(source_link)
    if os.path.isabs(raw):
        return raw
    link_dir = os.path.abspath(os.fspath(source_link.parent))
    target = Path(os.path.abspath(os.path.join(link_dir, raw)))
    root = Path(os.path.abspath(os.fspath(mirror_root)))
    try:
        relative = target.relative_to(root)
    except ValueError:
        return str(target)
    if (
        len(relative.parts) == 1
        and relative.name.casefold() in GIT_HOOK_NAMES_CASEFOLDED
    ):
        # The managed directory has a generated wrapper for each standard hook.
        # A relative link would resolve to that wrapper instead of the original
        # prior hook and could replace the prior hook's use of the helper.
        return str(target)
    return raw


def _copy_symlink(source_link, destination_link, mirror_root):
    os.symlink(
        _mirror_link_target(source_link, mirror_root),
        destination_link,
        target_is_directory=source_link.is_dir(),
    )


def _copy_mirror_tree(source, destination, mirror_root):
    destination.mkdir(exist_ok=True)
    with os.scandir(source) as entries:
        for entry in entries:
            source_entry = Path(entry.path)
            destination_entry = destination / entry.name
            if source_entry.is_symlink():
                _copy_symlink(source_entry, destination_entry, mirror_root)
            elif source_entry.is_dir():
                _copy_mirror_tree(
                    source_entry, destination_entry, mirror_root
                )
            else:
                shutil.copy2(
                    source_entry, destination_entry, follow_symlinks=False
                )
    shutil.copystat(source, destination)


def _stage_mirrors(prior_dir, names, install_dir):
    staged = []
    try:
        for name in sorted(names):
            source = prior_dir / name
            if not source.exists() and not source.is_symlink():
                raise RuntimeError(
                    f"prior hooks helper disappeared while staging: {source}"
                )
            if (
                source.is_dir()
                and not source.is_symlink()
                and _trees_overlap(source, install_dir)
            ):
                raise RuntimeError(
                    f"cannot mirror {source}: {install_dir} overlaps the "
                    "source tree"
                )
            if not _is_windows():
                fd, temp_name = tempfile.mkstemp(
                    prefix=".mirror-", suffix=".tmp", dir=str(install_dir)
                )
                os.close(fd)
                temp = Path(temp_name)
                try:
                    temp.unlink()
                    os.symlink(str(source), temp)
                except BaseException:
                    _discard_path(temp)
                    raise
                staged.append((temp, install_dir / name))
                continue
            if source.is_dir() and not source.is_symlink():
                temp = Path(tempfile.mkdtemp(
                    prefix=".mirror-", dir=str(install_dir)
                ))
                try:
                    _copy_mirror_tree(source, temp, prior_dir)
                except BaseException:
                    _discard_path(temp)
                    raise
            else:
                fd, temp_name = tempfile.mkstemp(
                    prefix=".mirror-", suffix=".tmp", dir=str(install_dir)
                )
                os.close(fd)
                temp = Path(temp_name)
                try:
                    # copy2 must create a symlink at this path, so the mkstemp
                    # placeholder cannot remain.
                    temp.unlink()
                    if source.is_symlink():
                        _copy_symlink(source, temp, prior_dir)
                    else:
                        shutil.copy2(
                            str(source), str(temp), follow_symlinks=False
                        )
                except BaseException:
                    _discard_path(temp)
                    raise
            staged.append((temp, install_dir / name))
    except BaseException:
        _discard_staged(staged)
        raise
    return staged


def _discard_path(path):
    try:
        if path.is_symlink() or path.is_file():
            path.unlink()
        elif path.is_dir():
            shutil.rmtree(path)
    except FileNotFoundError:
        pass


def _commit_staged(staged):
    for temp, path in staged:
        temp_is_directory = temp.is_dir() and not temp.is_symlink()
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        elif temp_is_directory and (path.is_symlink() or path.is_file()):
            path.unlink()
        os.replace(temp, path)


def _discard_staged(staged):
    for temp, _ in staged:
        _discard_path(temp)


def _replace_files(files):
    staged = _stage_files(files)
    try:
        _commit_staged(staged)
    finally:
        _discard_staged(staged)


def _remove_owned_entry(install_dir, name, allow_directory=False):
    target = install_dir / name
    if target.is_symlink() or target.is_file():
        target.unlink()
    elif allow_directory and target.is_dir():
        shutil.rmtree(target)


def _remove_owned_files(install_dir, state_dir, metadata):
    installed = set(metadata.get("installed_hooks", [])) if metadata else set()
    mirrored = (
        set(metadata.get("mirrored_entries", [])) if metadata else set()
    )
    for name in installed | mirrored:
        _remove_owned_entry(
            install_dir, name, allow_directory=name in mirrored
        )
    for name in (SCANNER_NAME, INSTALLER_STATE_NAME, METADATA_NAME):
        target = state_dir / name
        if target.is_file():
            target.unlink()
    for directory in (install_dir, state_dir):
        try:
            directory.rmdir()
        except OSError:
            pass


def _filesystem_name_key(name):
    return unicodedata.normalize("NFC", name).casefold()


def _check_planned_collisions(directory, planned_names, owned_names, action):
    planned = set(planned_names)
    owned = set(owned_names)
    grouped = {}
    for name in planned | owned:
        grouped.setdefault(_filesystem_name_key(name), set()).add(name)
    aliases = [
        sorted(names) for names in grouped.values() if len(names) > 1
    ]
    if aliases:
        formatted = "; ".join(", ".join(names) for names in sorted(aliases))
        raise RuntimeError(
            f"hook and helper names collide on case-insensitive filesystems: "
            f"{formatted}; refusing to {action}"
        )
    if not directory.is_dir():
        return
    existing = [entry.name for entry in directory.iterdir()]
    collisions = sorted(
        name for name in planned
        if name not in owned
        and any(
            other == name
            or _filesystem_name_key(other) == _filesystem_name_key(name)
            for other in existing
        )
    )
    if collisions:
        raise RuntimeError(
            f"{directory} already contains files the installer would "
            f"overwrite: {', '.join(collisions)}; move them out of the way "
            f"before {action}"
        )



def _metadata_bytes(
    previous_local, previous_effective, hook_names, mirrored_names=()
):
    metadata = {
        "version": MARKER_VERSION,
        "previous_local_hooks_path": previous_local,
        "previous_effective_hooks_path": str(previous_effective),
        "installed_hooks": sorted(hook_names),
        "mirrored_entries": sorted(mirrored_names),
    }
    return (json.dumps(metadata, indent=2, sort_keys=True) + "\n").encode(
        "utf-8"
    )


def _prepare_install(top, install_dir, state_dir, config_path):
    _reject_hooks_policy_includes(top, config_path, "install")
    metadata_path = state_dir / METADATA_NAME
    old_metadata = _read_metadata(metadata_path)
    current_local, current_effective = _configuration_snapshot(top, "install")
    managed = _resolved_identity(current_effective) == install_dir

    if managed and old_metadata is None:
        raise RuntimeError(
            f"{install_dir} is the active hooks directory but its installation "
            f"metadata is missing; inspect {metadata_path} and restore "
            "core.hooksPath manually"
        )
    if managed:
        previous_local = old_metadata.get("previous_local_hooks_path")
        previous_effective = Path(
            old_metadata["previous_effective_hooks_path"]
        )
    else:
        previous_local = current_local
        previous_effective = current_effective
    if old_metadata:
        old_installed = set(old_metadata.get("installed_hooks", []))
        old_mirrored = set(old_metadata.get("mirrored_entries", []))
    else:
        old_installed = set()
        old_mirrored = set()

    for managed_dir in (install_dir, state_dir):
        if _trees_overlap(previous_effective, managed_dir):
            raise RuntimeError(
                f"previous hooks directory {previous_effective} overlaps the "
                f"managed directory {managed_dir}; move core.hooksPath outside "
                "the managed directories and retry"
            )

    scanner_source = Path(__file__).resolve().with_name(SCANNER_NAME)
    installer_source = Path(__file__).resolve()
    if not scanner_source.is_file():
        raise RuntimeError(f"scanner not found: {scanner_source}")

    hook_names = _prior_hook_names()
    mirror_names = _prior_helper_names(previous_effective, hook_names)
    owned = old_installed | old_mirrored if old_metadata else set()
    _check_planned_collisions(
        install_dir, hook_names | mirror_names, owned, "install"
    )
    internal_names = {
        METADATA_NAME, SCANNER_NAME, INSTALLER_STATE_NAME,
    }
    _check_planned_collisions(
        state_dir,
        internal_names,
        internal_names if old_metadata else set(),
        "install",
    )
    files = [
        # Record ownership of both the old and new hook/helper sets before
        # touching wrappers. If refresh is interrupted, a later restore can
        # still identify and remove every installer-owned entry.
        (
            metadata_path,
            _metadata_bytes(
                previous_local, previous_effective,
                old_installed | hook_names, old_mirrored | mirror_names,
            ),
            0o644,
        ),
        (state_dir / SCANNER_NAME, scanner_source.read_bytes(), 0o644),
        (state_dir / INSTALLER_STATE_NAME, installer_source.read_bytes(), 0o644),
    ]
    empty_tree = _empty_tree_id(top)
    for name in sorted(hook_names):
        body = _wrapper_body(previous_effective, name, state_dir, empty_tree)
        files.append((install_dir / name, os.fsencode(body), 0o755))
    install_dir.mkdir(parents=True, exist_ok=True)
    state_dir.mkdir(parents=True, exist_ok=True)
    staged = _stage_files(files)
    staged_mirrors = []
    try:
        staged_mirrors = _stage_mirrors(
            previous_effective, mirror_names, install_dir
        )
        final_metadata = _metadata_bytes(
            previous_local, previous_effective, hook_names, mirror_names
        )
        staged_final = _stage_files([(metadata_path, final_metadata, 0o644)])
    except BaseException:
        _discard_staged(staged)
        _discard_staged(staged_mirrors)
        raise
    return (
        current_local,
        current_effective,
        previous_effective,
        old_installed,
        hook_names,
        staged,
        staged_final,
        old_mirrored,
        mirror_names,
        staged_mirrors,
    )


def _sync_mirrors():
    """Refresh helper mirrors before a delegated hook runs.

    A hook manager can add helpers after installation. The wrapper runs this
    copy of the installer from the state directory, so the delegated check
    sees the current helper set instead of rejecting valid work or skipping
    policy.
    """
    state_dir = Path(__file__).resolve().parent
    install_dir = state_dir.with_name(INSTALL_DIR_NAME)
    common = state_dir.parent
    metadata_path = state_dir / METADATA_NAME
    with _operation_lock(common):
        metadata = _read_metadata(metadata_path)
        if metadata is None:
            raise RuntimeError(f"installation metadata not found: {metadata_path}")
        previous_effective = Path(
            metadata["previous_effective_hooks_path"]
        )
        installed = set(metadata.get("installed_hooks", []))
        old_mirrored = set(metadata.get("mirrored_entries", []))
        mirror_names = _prior_helper_names(previous_effective, installed)
        # Equal names can still need refreshing: copies on Windows can change
        # contents or type, and a stale replacement must regain its source.
        owned = installed | old_mirrored
        _check_planned_collisions(
            install_dir,
            mirror_names - owned,
            owned,
            "synchronise hook helpers",
        )
        staged_mirrors = _stage_mirrors(
            previous_effective, mirror_names, install_dir
        )
        try:
            union_metadata = _metadata_bytes(
                metadata.get("previous_local_hooks_path"),
                previous_effective,
                installed,
                old_mirrored | mirror_names,
            )
            final_metadata = _metadata_bytes(
                metadata.get("previous_local_hooks_path"),
                previous_effective,
                installed,
                mirror_names,
            )
            staged_union = _stage_files(
                [(metadata_path, union_metadata, 0o644)]
            )
            try:
                staged_final = _stage_files(
                    [(metadata_path, final_metadata, 0o644)]
                )
            except BaseException:
                _discard_staged(staged_union)
                raise
            try:
                # Record ownership of new helpers before their mirrors appear.
                _commit_staged(staged_union)
                _commit_staged(staged_mirrors)
                for name in sorted(old_mirrored - mirror_names - installed):
                    _remove_owned_entry(
                        install_dir, name, allow_directory=True
                    )
                _commit_staged(staged_final)
            except BaseException:
                _discard_staged(staged_final)
                raise
        finally:
            _discard_staged(staged_mirrors)


def _managed_directories(common):
    state_path = common / STATE_DIR_NAME
    if state_path.is_symlink():
        raise RuntimeError(
            f"installation state directory {state_path} is a symlink; "
            "move it aside and reinstall so the installed synchronizer "
            "can find the managed hooks directory"
        )
    install_dir = (common / INSTALL_DIR_NAME).resolve()
    state_dir = state_path.resolve()
    if _trees_overlap(install_dir, state_dir):
        raise RuntimeError(
            f"managed hooks directory {install_dir} overlaps managed state "
            f"directory {state_dir}; remove the symlink and reinstall"
        )
    return install_dir, state_dir


def install():
    _require_supported_git_version()
    top, common = _repo_paths()
    install_dir, state_dir = _managed_directories(common)
    logical_config_path = _logical_local_config_path(common)
    with _operation_lock(common):
        prepared = _prepare_install(
            top, install_dir, state_dir, logical_config_path
        )
        staged = prepared[5]
        staged_final = prepared[6]
        staged_mirrors = prepared[9]
        try:
            with _git_config_lock(common) as config_lock:
                _install_locked(
                    top, common, install_dir, state_dir, config_lock, prepared,
                    logical_config_path,
                )
        finally:
            _discard_staged(staged)
            _discard_staged(staged_final)
            _discard_staged(staged_mirrors)


def _install_locked(
    top, common, install_dir, state_dir, config_lock, prepared,
    logical_config_path
):
    (
        staged_local,
        staged_effective,
        previous_effective,
        old_installed,
        hook_names,
        staged,
        staged_final,
        old_mirrored,
        mirror_names,
        staged_mirrors,
    ) = prepared
    _reject_hooks_policy_includes(top, logical_config_path, "install")
    fresh_local, fresh_effective = _configuration_snapshot(top, "install")
    if fresh_local != staged_local or fresh_effective != staged_effective:
        raise RuntimeError(
            "Git hooks configuration changed while installation was being "
            "staged; retry"
        )
    metadata_path = state_dir / METADATA_NAME
    _commit_staged(staged)

    stale_names = old_installed - hook_names
    for name in sorted(stale_names):
        _remove_owned_entry(install_dir, name)
    stale_mirrors = old_mirrored - mirror_names - hook_names
    for name in sorted(stale_mirrors):
        _remove_owned_entry(install_dir, name, allow_directory=True)

    _commit_staged(staged_mirrors)
    _commit_staged(staged_final)
    _set_local_hooks_path(config_lock, str(install_dir))
    try:
        after_scope, after_configured = _configured_hooks_path()
        after_local = _local_hooks_path()
        confirmed_effective = _effective_hooks_dir(top, after_configured)
        if (
            after_scope != "local"
            or not _selects_directory(after_configured, top, install_dir)
            or not _selects_directory(after_local, top, install_dir)
            or _resolved_identity(confirmed_effective) != install_dir
        ):
            raise RuntimeError(
                f"core.hooksPath did not resolve to {install_dir} after "
                f"installation (scope={after_scope}, "
                f"effective={confirmed_effective}); inspect Git configuration"
            )
    except BaseException:
        # A later unconditional include can keep its value effective after the
        # local write. Roll back only if our direct write is still present.
        with _git_config_lock(common) as rollback_lock:
            if _selects_directory(_local_hooks_path(), top, install_dir):
                if staged_local is None:
                    _unset_local_hooks_path(rollback_lock)
                else:
                    _set_local_hooks_path(rollback_lock, staged_local)
        raise
    print(f"Installed secret-scan hook in {install_dir}")
    if previous_effective.is_dir():
        print(f"Preserving hooks from {previous_effective}")


def restore():
    _require_supported_git_version()
    top, common = _repo_paths()
    install_dir, state_dir = _managed_directories(common)
    with _operation_lock(common):
        with _git_config_lock(common) as config_lock:
            _restore_locked(top, install_dir, state_dir, config_lock, common)


def _restore_locked(top, install_dir, state_dir, config_lock, common):
    metadata_path = state_dir / METADATA_NAME
    metadata = _read_metadata(metadata_path)
    if metadata is None:
        raise RuntimeError(f"installation metadata not found: {metadata_path}")
    current_local, current_effective = _configuration_snapshot(
        top, "restore"
    )
    selects_install = (
        _selects_directory(current_local, top, install_dir)
        and _resolved_identity(current_effective) == install_dir
    )
    previous_local = metadata.get("previous_local_hooks_path")
    previous_effective = Path(
        metadata["previous_effective_hooks_path"]
    )
    already_restored = (
        current_local == previous_local
        and _resolved_identity(current_effective)
        == _resolved_identity(previous_effective)
    )
    if not selects_install and not already_restored:
        raise RuntimeError(
            f"core.hooksPath no longer selects {install_dir}; refusing to "
            "overwrite a later hooks configuration"
        )
    if selects_install:
        worktree_selections = [
            (worktree, scope)
            for worktree, scope in _worktrees_selecting_directory(
                top, install_dir
            )
            if scope == "worktree" and worktree.resolve() != top.resolve()
        ]
        if worktree_selections:
            worktree = worktree_selections[0][0]
            raise RuntimeError(
                f"core.hooksPath in worktree {worktree} still selects "
                f"{install_dir}; refusing to restore hooks that it uses"
            )
        if previous_local is None:
            _unset_local_hooks_path(config_lock)
        else:
            _set_local_hooks_path(config_lock, previous_local)

    def cleanup_and_verify():
        after_local = _local_hooks_path()
        _, after_configured = _configured_hooks_path()
        after_effective = _effective_hooks_dir(top, after_configured)
        if (
            _selects_directory(after_local, top, install_dir)
            or _resolved_identity(after_effective) == install_dir
        ):
            raise RuntimeError(
                f"core.hooksPath still selects {install_dir} after restore; "
                "refusing to remove its hook files"
            )
        if previous_local is not None and after_local != previous_local:
            raise RuntimeError(
                "core.hooksPath did not restore the recorded local value; "
                "refusing to remove its hook files"
            )
        lingering_worktrees = _worktrees_selecting_directory(top, install_dir)
        if lingering_worktrees:
            worktree = lingering_worktrees[0][0]
            raise RuntimeError(
                f"core.hooksPath in worktree {worktree} still selects "
                f"{install_dir}; refusing to remove its hook files"
            )
        _remove_owned_files(install_dir, state_dir, metadata)
        lingering_after_cleanup = _worktrees_selecting_directory(
            top, install_dir
        )
        if lingering_after_cleanup:
            worktree = lingering_after_cleanup[0][0]
            raise RuntimeError(
                f"core.hooksPath in worktree {worktree} still selects "
                f"{install_dir} after restore cleanup; reinstall the hook "
                "or restore that worktree's hooks configuration"
            )
        _, after_cleanup = _configured_hooks_path()
        if (
            _selects_directory(_local_hooks_path(), top, install_dir)
            or _resolved_identity(
                _effective_hooks_dir(top, after_cleanup)
            ) == install_dir
        ):
            raise RuntimeError(
                f"core.hooksPath selects {install_dir} again after restore "
                "cleanup; reinstall or unset it"
            )

    if selects_install:
        with _git_config_lock(common):
            cleanup_and_verify()
    else:
        cleanup_and_verify()
    print("Restored the previous Git hooks configuration")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--restore", action="store_true",
        help="restore the core.hooksPath value that existed before installation",
    )
    parser.add_argument(
        "--sync-mirrors", action="store_true",
        help=argparse.SUPPRESS,
    )
    args = parser.parse_args(argv)
    try:
        if args.sync_mirrors:
            _sync_mirrors()
        elif args.restore:
            restore()
        else:
            install()
    except RuntimeError as error:
        sys.stderr.write(f"error: {error}\n")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
