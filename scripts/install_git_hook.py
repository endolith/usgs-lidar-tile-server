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
from contextlib import contextmanager
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import time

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
LOCK_NAME = "secret-scan-hooks.lock"
METADATA_NAME = "install.json"
SCANNER_NAME = "check_secrets.py"
RESERVED_NAMES = frozenset({METADATA_NAME, SCANNER_NAME})
CONFIG_LOCK_TIMEOUT = 10.0

# Git chooses hooks by name. Wrapping standard hooks whose absence preserves
# Git's default behavior lets a hook manager enable a new check in the previous
# directory without reinstalling; a missing prior hook is then a no-op, just as
# if no wrapper existed. A present push-to-checkout hook replaces Git's default
# worktree update, so wrap it only when an executable prior hook exists.
GIT_HOOK_NAMES = frozenset({
    "applypatch-msg", "pre-applypatch", "post-applypatch", "pre-commit",
    "pre-merge-commit", "prepare-commit-msg", "commit-msg", "post-commit",
    "pre-rebase", "post-checkout", "post-merge", "pre-push", "pre-receive",
    "update", "proc-receive", "post-receive", "post-update",
    "reference-transaction", "pre-auto-gc",
    "post-rewrite", "sendemail-validate", "fsmonitor-watchman",
    "p4-changelist", "p4-prepare-changelist", "p4-post-changelist",
    "p4-pre-submit", "post-index-change",
})


def _without_output_terminator(output):
    """Drop Git's single trailing LF without trimming path whitespace."""
    return output[:-1] if output.endswith(b"\n") else output


def _git(*args, check=True, input_data=None):
    result = subprocess.run(
        ["git", *args], input=input_data, capture_output=True, check=False
    )
    if check and result.returncode != 0:
        stderr = result.stderr.decode("utf-8", errors="replace").strip()
        stdout = result.stdout.decode("utf-8", errors="replace").strip()
        message = stderr or stdout
        raise RuntimeError(f"git {' '.join(args)} failed: {message}")
    return result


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


def _local_config_path(common):
    """Resolve a symlinked config so the lock protects Git's actual target."""
    return (common / "config").resolve()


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
    common_raw = _git_path(
        _git("-C", str(top), "rev-parse", "--git-common-dir")
    )
    common = Path(common_raw)
    if not common.is_absolute():
        common = top / common
    common = common.resolve()
    return top, common


def _absolute_hook_path(raw, top):
    path = Path(os.path.expanduser(raw))
    if not path.is_absolute():
        path = top / path
    return Path(os.path.abspath(str(path)))


def _resolved_identity(path):
    return path.resolve()


def _configured_hooks_path():
    result = _git("config", "--show-scope", "--get", "core.hooksPath", check=False)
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


def _effective_hooks_dir(top, configured):
    if configured is not None:
        return _absolute_hook_path(configured, top)
    default = _git_path(
        _git("-C", str(top), "rev-parse", "--git-path", "hooks")
    )
    return _absolute_hook_path(default, top)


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
    path = Path(os.path.expanduser(raw))
    if not path.is_absolute():
        path = config_path.parent / path
    return path.resolve()


def _conditional_hooks_include(config_path):
    """Find a conditional include chain that can set core.hooksPath."""
    pending = [(config_path.resolve(), False)]
    visited = set()
    while pending:
        path, conditional = pending.pop()
        state = (path, conditional)
        if state in visited:
            continue
        visited.add(state)
        if not path.is_file():
            continue
        for key, value in _config_entries(path):
            lowered = key.lower()
            if conditional and lowered == "core.hookspath":
                return path
            if value is None:
                continue
            if lowered == "include.path":
                pending.append((_include_target(path, value), conditional))
            elif lowered.startswith("includeif.") and lowered.endswith(".path"):
                pending.append((_include_target(path, value), True))
    return None


def _reject_conditional_hooks_includes(config_path, action):
    included = _conditional_hooks_include(config_path)
    if included is None:
        return
    raise RuntimeError(
        f"conditional include {included} can set core.hooksPath; switching "
        f"branches could disable the installed scanner, refusing to {action}"
    )


def _selects_directory(raw, top, install_dir):
    return (
        raw is not None
        and _resolved_identity(_absolute_hook_path(raw, top)) == install_dir
    )


def _local_hooks_path():
    result = _git("config", "--local", "--get", "core.hooksPath", check=False)
    if result.returncode == 0:
        return _git_path(result)
    if result.returncode == 1:
        return None
    stderr = result.stderr.decode("utf-8", errors="replace").strip()
    raise RuntimeError(stderr or "could not read core.hooksPath")


def _read_metadata(path):
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("version") != MARKER_VERSION:
        return None
    return data


def _prior_hook_names(prior_dir):
    names = set(GIT_HOOK_NAMES)
    if prior_dir.is_dir():
        for entry in prior_dir.iterdir():
            if entry.name in RESERVED_NAMES:
                continue
            if entry.is_file() and os.access(entry, os.X_OK):
                names.add(entry.name)
    return names - RESERVED_NAMES


def _empty_tree_id(top):
    return _git_path(
        _git(
            "-C", str(top), "hash-object", "-t", "tree", "--stdin",
            input_data=b"",
        )
    )


def _wrapper_body(prior_dir, name, install_dir, empty_tree):
    prior = shlex.quote(str(prior_dir / name))
    if name == "pre-commit":
        scanner = shlex.quote(str(install_dir / SCANNER_NAME))
        return f"""#!/bin/sh
# Generated by scripts/install_git_hook.py; rerun it instead of editing.
prior={prior}
scanner={scanner}
scanner_script=$(cat "$scanner") || exit 1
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


def _commit_staged(staged):
    for temp, path in staged:
        os.replace(temp, path)


def _discard_staged(staged):
    for temp, _ in staged:
        try:
            temp.unlink()
        except FileNotFoundError:
            pass


def _replace_files(files):
    staged = _stage_files(files)
    try:
        _commit_staged(staged)
    finally:
        _discard_staged(staged)


def _remove_owned_files(install_dir, metadata):
    if not install_dir.is_dir():
        return
    names = set(metadata.get("installed_hooks", [])) if metadata else set()
    for name in names:
        if name in {SCANNER_NAME, METADATA_NAME}:
            continue
        target = install_dir / name
        if target.is_file():
            target.unlink()
    for name in (SCANNER_NAME, METADATA_NAME):
        target = install_dir / name
        if target.is_file():
            target.unlink()
    try:
        install_dir.rmdir()
    except OSError:
        pass


def _metadata_bytes(previous_local, previous_effective, hook_names):
    metadata = {
        "version": MARKER_VERSION,
        "previous_local_hooks_path": previous_local,
        "previous_effective_hooks_path": str(previous_effective),
        "installed_hooks": sorted(hook_names),
    }
    return (json.dumps(metadata, indent=2, sort_keys=True) + "\n").encode(
        "utf-8"
    )


def _prepare_install(top, install_dir):
    _reject_conditional_hooks_includes(
        _local_config_path(install_dir.parent), "install"
    )
    metadata_path = install_dir / METADATA_NAME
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
        old_installed -= RESERVED_NAMES
    else:
        old_installed = set()

    scanner_source = Path(__file__).resolve().with_name(SCANNER_NAME)
    if not scanner_source.is_file():
        raise RuntimeError(f"scanner not found: {scanner_source}")

    hook_names = _prior_hook_names(previous_effective)
    files = [
        # Record ownership of both the old and new hook sets before touching
        # wrappers. If refresh is interrupted, a later restore can still
        # identify and remove every installer-owned file.
        (
            metadata_path,
            _metadata_bytes(
                previous_local, previous_effective, old_installed | hook_names
            ),
            0o644,
        ),
        (install_dir / SCANNER_NAME, scanner_source.read_bytes(), 0o644),
    ]
    empty_tree = _empty_tree_id(top)
    for name in sorted(hook_names):
        body = _wrapper_body(previous_effective, name, install_dir, empty_tree)
        files.append((install_dir / name, body.encode("utf-8"), 0o755))
    install_dir.mkdir(parents=True, exist_ok=True)
    staged = _stage_files(files)
    try:
        final_metadata = _metadata_bytes(
            previous_local, previous_effective, hook_names
        )
        staged_final = _stage_files([(metadata_path, final_metadata, 0o644)])
    except BaseException:
        _discard_staged(staged)
        raise
    return (
        current_local,
        current_effective,
        previous_effective,
        old_installed,
        hook_names,
        staged,
        staged_final,
    )


def install():
    top, common = _repo_paths()
    install_dir = (common / INSTALL_DIR_NAME).resolve()
    with _operation_lock(common):
        prepared = _prepare_install(top, install_dir)
        staged = prepared[5]
        staged_final = prepared[6]
        try:
            with _git_config_lock(common) as config_lock:
                _install_locked(top, install_dir, config_lock, prepared)
        finally:
            _discard_staged(staged)
            _discard_staged(staged_final)


def _install_locked(top, install_dir, config_lock, prepared):
    (
        staged_local,
        staged_effective,
        previous_effective,
        old_installed,
        hook_names,
        staged,
        staged_final,
    ) = prepared
    _reject_conditional_hooks_includes(config_lock.config_path, "install")
    fresh_local, fresh_effective = _configuration_snapshot(top, "install")
    if fresh_local != staged_local or fresh_effective != staged_effective:
        raise RuntimeError(
            "Git hooks configuration changed while installation was being "
            "staged; retry"
        )
    metadata_path = install_dir / METADATA_NAME
    _commit_staged(staged)

    stale_names = old_installed - hook_names
    for name in sorted(stale_names):
        stale = install_dir / name
        if stale.is_file():
            stale.unlink()

    _commit_staged(staged_final)
    _set_local_hooks_path(config_lock, str(install_dir))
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
            f"core.hooksPath did not resolve to {install_dir} after installation "
            f"(scope={after_scope}, effective={confirmed_effective}); inspect "
            "Git configuration"
        )
    print(f"Installed secret-scan hook in {install_dir}")
    if previous_effective.is_dir():
        print(f"Preserving hooks from {previous_effective}")


def restore():
    top, common = _repo_paths()
    install_dir = (common / INSTALL_DIR_NAME).resolve()
    with _operation_lock(common):
        with _git_config_lock(common) as config_lock:
            _restore_locked(top, install_dir, config_lock)


def _restore_locked(top, install_dir, config_lock):
    metadata_path = install_dir / METADATA_NAME
    metadata = _read_metadata(metadata_path)
    if metadata is None:
        raise RuntimeError(f"installation metadata not found: {metadata_path}")
    current_local, current_effective = _configuration_snapshot(
        top, "restore"
    )
    if (
        not _selects_directory(current_local, top, install_dir)
        or _resolved_identity(current_effective) != install_dir
    ):
        raise RuntimeError(
            f"core.hooksPath no longer selects {install_dir}; refusing to "
            "overwrite a later hooks configuration"
        )
    previous_local = metadata.get("previous_local_hooks_path")
    if previous_local is None:
        _unset_local_hooks_path(config_lock)
    else:
        _set_local_hooks_path(config_lock, previous_local)
    after_local = _local_hooks_path()
    after_scope, after_configured = _configured_hooks_path()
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
    _remove_owned_files(install_dir, metadata)
    print("Restored the previous Git hooks configuration")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--restore", action="store_true",
        help="restore the core.hooksPath value that existed before installation",
    )
    args = parser.parse_args(argv)
    try:
        if args.restore:
            restore()
        else:
            install()
    except RuntimeError as error:
        sys.stderr.write(f"error: {error}\n")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
