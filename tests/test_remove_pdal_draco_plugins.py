import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest


if os.name != "posix" or not hasattr(os, "geteuid") or shutil.which("bash") is None:
    pytest.skip("requires Bash and POSIX file permissions", allow_module_level=True)

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "remove-pdal-draco-plugins.sh"


def run_script(*args, env_prefix=None, cwd=None):
    env = os.environ.copy()
    env.pop("CONDA_PREFIX", None)
    if env_prefix is not None:
        env["CONDA_PREFIX"] = str(env_prefix)
    return subprocess.run(
        ["bash", str(SCRIPT), *map(str, args)],
        capture_output=True,
        text=True,
        env=env,
        cwd=cwd,
    )


def make_env(tmp_path):
    prefix = tmp_path / "env"
    (prefix / "lib" / "pdal").mkdir(parents=True)
    return prefix


def touch_plugins(prefix, names):
    paths = {}
    for relative in names:
        path = prefix / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"plugin")
        paths[relative] = path
    return paths


def test_removes_draco_plugins_from_lib_and_pdal_lib(tmp_path):
    prefix = make_env(tmp_path)
    files = touch_plugins(
        prefix,
        [
            "lib/libpdal_plugin_reader_draco.so",
            "lib/libpdal_plugin_writer_draco.so",
            "lib/libpdal_plugin_reader_draco.so.15",
            "lib/libpdal_plugin_writer_draco.so.15.2.0",
            "lib/libpdal_plugin_reader_draco.dylib",
            "lib/libpdal_plugin_reader_draco.dylib.1",
            "lib/pdal/libpdal_plugin_reader_draco.so",
            "lib/pdal/libpdal_plugin_writer_draco.dylib",
            "lib/libpdal_plugin_reader_las.so",
            "lib/pdal/libpdal_plugin_writer_las.so",
            "lib/libunrelated.so",
        ],
    )

    result = run_script(env_prefix=prefix)

    assert result.returncode == 0, result.stderr
    for relative in (
        "lib/libpdal_plugin_reader_draco.so",
        "lib/libpdal_plugin_writer_draco.so",
        "lib/libpdal_plugin_reader_draco.so.15",
        "lib/libpdal_plugin_writer_draco.so.15.2.0",
        "lib/libpdal_plugin_reader_draco.dylib",
        "lib/libpdal_plugin_reader_draco.dylib.1",
        "lib/pdal/libpdal_plugin_reader_draco.so",
        "lib/pdal/libpdal_plugin_writer_draco.dylib",
    ):
        assert not files[relative].exists()
    for relative in (
        "lib/libpdal_plugin_reader_las.so",
        "lib/pdal/libpdal_plugin_writer_las.so",
        "lib/libunrelated.so",
    ):
        assert files[relative].exists()


def test_accepts_positional_prefix_and_reports_clean_noop(tmp_path):
    prefix = make_env(tmp_path)
    touch_plugins(prefix, ["lib/libpdal_plugin_reader_las.so"])

    result = run_script(prefix)

    assert result.returncode == 0
    assert "nothing to remove" in result.stderr
    assert (prefix / "lib/libpdal_plugin_reader_las.so").exists()


def test_removes_plugins_when_relative_prefix_starts_with_dash(tmp_path):
    prefix = tmp_path / "-env"
    (prefix / "lib").mkdir(parents=True)
    plugin = touch_plugins(prefix, ["lib/libpdal_plugin_reader_draco.so"])[
        "lib/libpdal_plugin_reader_draco.so"
    ]

    result = run_script("-env", cwd=tmp_path)

    assert result.returncode == 0, result.stderr
    assert not plugin.exists()


def test_works_when_pdal_subdir_is_missing(tmp_path):
    prefix = make_env(tmp_path)
    (prefix / "lib" / "pdal").rmdir()
    plugin = touch_plugins(prefix, ["lib/libpdal_plugin_reader_draco.so"])[
        "lib/libpdal_plugin_reader_draco.so"
    ]

    result = run_script(env_prefix=prefix)

    assert result.returncode == 0, result.stderr
    assert not plugin.exists()


@pytest.mark.parametrize("case", ["missing_env", "missing_lib", "no_prefix"])
def test_fails_for_invalid_environment(tmp_path, case):
    if case == "missing_env":
        prefix = tmp_path / "does-not-exist"
    elif case == "missing_lib":
        prefix = tmp_path / "env"
        prefix.mkdir()
    else:
        prefix = None

    result = run_script(env_prefix=prefix)

    assert result.returncode == 1
    if case == "missing_env":
        assert "Environment root does not exist" in result.stderr
    elif case == "missing_lib":
        assert "no lib directory" in result.stderr
    else:
        assert "Set CONDA_PREFIX" in result.stderr


@pytest.mark.skipif(os.geteuid() == 0, reason="root can search permissionless directories")
def test_fails_when_plugin_directory_is_unsearchable(tmp_path):
    prefix = make_env(tmp_path)
    libdir = prefix / "lib"
    libdir.chmod(0)
    try:
        result = run_script(env_prefix=prefix)
    finally:
        libdir.chmod(stat.S_IRWXU)

    assert result.returncode == 1
    assert "Cannot search" in result.stderr
