"""Tests that execute push_to_ecr.bat's publishing guards and tag flow.

On Windows the tests run the actual batch file through cmd.exe with `.cmd`
command stubs first on PATH. Linux CI uses a small interpreter for the batch
subset this script uses. Both replace command executions with controlled
responses so build, login, push, and promotion failures are deterministic.
"""

import os
import re
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "push_to_ecr.bat"
IMAGE = "lidar-tile-generator"
REGISTRY = "123456789012.dkr.ecr.us-east-2.amazonaws.com"


def _expand(text, env):
    return re.sub(
        r"%([^%]+)%",
        lambda match: env.get(match.group(1).upper(), ""),
        text,
    )


class FakeBatchShell:
    """Record commands and return controlled exit codes/outputs."""

    def __init__(self, overrides=None, env=None):
        self.overrides = overrides or {}
        self.commands = []
        self.env = {key.upper(): value for key, value in (env or {}).items()}
        self.output = []
        self.errorlevel = 0

    def _response(self, command):
        for prefix in sorted(self.overrides, key=len, reverse=True):
            if command.startswith(prefix):
                return self.overrides[prefix]
        if command.startswith("git rev-parse"):
            return 0, "abc1234\n"
        if command.startswith("powershell "):
            return 0, "run123\n"
        if command.startswith("aws ecr get-login-password"):
            return 0, "password\n"
        if command.startswith("docker "):
            return 0, ""
        raise AssertionError(f"Unexpected command: {command}")

    def _run_one(self, command):
        expanded = _expand(command.strip(), self.env)
        self.commands.append(expanded)
        return self._response(expanded)

    def run(self, command):
        if "|" in command:
            result = (0, "")
            for part in command.split("|"):
                result = self._run_one(part)
            return result
        return self._run_one(command)


def _collect_block(lines, start):
    """Return block lines and the line index after the closing parenthesis."""
    block = []
    index = start
    while index < len(lines):
        stripped = lines[index].strip()
        index += 1
        if stripped == ")":
            return block, index
        block.append(lines[index - 1])
    raise AssertionError("Unterminated batch block")


def _execute_lines(lines, shell, start=0):
    index = start
    while index < len(lines):
        raw = lines[index].strip()
        index += 1
        lower = raw.lower()
        if not raw or lower in ("@echo off", "setlocal enableextensions"):
            continue
        if lower == "rem" or lower.startswith("rem "):
            continue
        if lower.startswith("echo"):
            shell.output.append(_expand(raw[4:].strip().lstrip("."), shell.env))
            continue
        if lower.startswith("set "):
            value = raw[4:].strip()
            if value.startswith('"') and value.endswith('"'):
                value = value[1:-1]
            name, assigned = value.split("=", 1)
            assigned = _expand(assigned, shell.env)
            if assigned:
                shell.env[name.upper()] = assigned
            else:
                shell.env.pop(name.upper(), None)
            continue
        if lower.startswith("exit /b"):
            parts = raw.split()
            return (int(parts[2]) if len(parts) > 2 else 0), index
        match = re.match(r'for /f .* %%(\w+) in \(\'(.*)\'\) do (.*)$', raw, re.I)
        if match:
            var_name, command, body = match.groups()
            code, stdout = shell.run(_expand(command, shell.env))
            shell.errorlevel = code
            if code == 0:
                for line in stdout.splitlines():
                    value = line.strip()
                    replaced = re.sub(
                        r"%%" + var_name, value, body, flags=re.I
                    )
                    if replaced.lower().startswith("set "):
                        assigned = replaced[4:].strip().split("=", 1)
                        shell.env[assigned[0].upper()] = assigned[1]
            continue
        match = re.match(r"if not defined (\w+) \($", raw, re.I)
        if match:
            block, index = _collect_block(lines, index)
            if match.group(1).upper() not in shell.env:
                code, _ = _execute_lines(block, shell)
                if code is not None:
                    return code, index
            continue
        match = re.match(r"if errorlevel (\d+) \($", raw, re.I)
        if match:
            block, index = _collect_block(lines, index)
            if shell.errorlevel >= int(match.group(1)):
                code, _ = _execute_lines(block, shell)
                if code is not None:
                    return code, index
            continue
        code, stdout = shell.run(_expand(raw, shell.env))
        shell.errorlevel = code
        if stdout:
            shell.output.append(stdout.rstrip("\n"))
    return None, index


def _write_cmd_stub(path, lines):
    path.write_text("\r\n".join(lines) + "\r\n", encoding="ascii")


def _cmd_script_text(text):
    """Prefix direct tool calls with `call` for batch-file stubs.

    Real docker/git/aws are executables, so cmd.exe returns from them directly.
    The test stubs are .cmd files; a batch file invokes another batch file
    without returning unless it uses `call`, so add that dispatch hop to a
    temporary copy without changing the script's commands or control flow.
    """
    lines = []
    for line in text.splitlines():
        stripped = line.lstrip()
        lower = stripped.lower()
        if stripped and not lower.startswith(("rem ", "echo ", "::")):
            for tool in ("docker ", "aws "):
                if lower.startswith(tool):
                    indent = line[: len(line) - len(stripped)]
                    line = f"{indent}call {stripped}"
                    break
        lines.append(line)
    return "\r\n".join(lines) + "\r\n"


def _run_with_cmd(overrides, env):
    """Execute push_to_ecr.bat under cmd.exe with controlled .cmd stubs."""
    overrides = overrides or {}
    with tempfile.TemporaryDirectory() as temp_dir:
        temp = Path(temp_dir)
        bin_dir = temp / "bin"
        bin_dir.mkdir()
        log = temp / "commands.log"
        script = temp / "push_to_ecr.bat"
        script.write_text(_cmd_script_text(SCRIPT.read_text()), encoding="utf-8")
        fail_git = any(key.startswith("git rev-parse") for key in overrides)
        fail_aws = any(key.startswith("aws ") for key in overrides)
        fail_build = any(
            key.startswith("docker build ") for key in overrides
        )
        fail_login = any(
            key.startswith("docker login ") for key in overrides
        )
        fail_tag = any(key.startswith("docker tag ") for key in overrides)
        fail_push = any(key.startswith("docker push ") for key in overrides)
        fail_buildx = any(
            key.startswith("docker buildx ") for key in overrides
        )
        _write_cmd_stub(bin_dir / "git.cmd", [
            "@echo off",
            '>>"%STUB_LOG%" echo git %*',
            'if not "%1"=="rev-parse" exit /b 0',
            f"if {1 if fail_git else 0}==1 exit /b 1",
            "echo abc1234",
            "exit /b 0",
        ])
        _write_cmd_stub(bin_dir / "powershell.cmd", [
            "@echo off",
            '>>"%STUB_LOG%" echo powershell %*',
            "echo run123",
            "exit /b 0",
        ])
        _write_cmd_stub(bin_dir / "aws.cmd", [
            "@echo off",
            '>>"%STUB_LOG%" echo aws %*',
            f"if {1 if fail_aws else 0}==1 exit /b 1",
            "echo password",
            "exit /b 0",
        ])
        _write_cmd_stub(bin_dir / "docker.cmd", [
            "@echo off",
            '>>"%STUB_LOG%" echo docker %*',
            'if "%1"=="buildx" goto buildx',
            'if "%1"=="build" if "%2"=="--platform" goto build',
            'if "%1"=="login" goto login',
            'if "%1"=="tag" goto tag',
            'if "%1"=="push" goto push',
            "exit /b 0",
            ":build",
            f"if {1 if fail_build else 0}==1 exit /b 1",
            "exit /b 0",
            ":buildx",
            f"if {1 if fail_buildx else 0}==1 exit /b 1",
            "exit /b 0",
            ":login",
            f"if {1 if fail_login else 0}==1 exit /b 1",
            "exit /b 0",
            ":tag",
            f"if {1 if fail_tag else 0}==1 exit /b 1",
            "exit /b 0",
            ":push",
            f"if {1 if fail_push else 0}==1 exit /b 1",
            "exit /b 0",
        ])
        run_env = os.environ.copy()
        run_env.update({key: str(value) for key, value in (env or {}).items()})
        run_env["STUB_LOG"] = str(log)
        run_env["PATH"] = str(bin_dir) + os.pathsep + run_env.get("PATH", "")
        result = subprocess.run(
            [os.environ.get("COMSPEC", "cmd.exe"), "/d", "/c",
             "push_to_ecr.bat"],
            cwd=temp, env=run_env, capture_output=True, text=True,
            encoding="utf-8", errors="replace",
        )
        commands = (
            log.read_text(encoding="utf-8", errors="replace").splitlines()
            if log.exists() else []
        )
        shell = FakeBatchShell(overrides, env)
        shell.commands = commands
        shell.output = result.stdout.splitlines()
        return result.returncode, shell


def run_push_script(overrides=None, env=None):
    if os.name == "nt":
        return _run_with_cmd(overrides, env)
    shell = FakeBatchShell(overrides, env)
    code, _ = _execute_lines(SCRIPT.read_text().splitlines(), shell)
    return (0 if code is None else code), shell


def test_failed_build_prevents_login_tag_push_and_promotion():
    """A failed docker build stops before ECR login, tags, push, or latest."""
    code, shell = run_push_script({"docker build --platform": (1, "")})

    assert code == 1
    assert any(
        line == "Docker build failed; no image was pushed."
        for line in shell.output
    )
    assert not any(
        command.startswith(
            ("aws ", "docker login", "docker tag", "docker push", "docker buildx")
        )
        for command in shell.commands
    )


def test_failed_git_lookup_does_not_reuse_inherited_commit():
    """A failed git lookup aborts before building even with stale GIT_COMMIT."""
    code, shell = run_push_script(
        {"git rev-parse": (1, "")}, env={"GIT_COMMIT": "stale"}
    )

    assert code == 1
    assert shell.commands == ["git rev-parse --short HEAD"]
    assert any(
        line == "Could not determine git commit hash; no image was pushed."
        for line in shell.output
    )


def test_successful_run_uses_same_run_tag_for_tag_push_and_latest():
    """One generated run tag is used consistently through build, tag, push, latest."""
    code, shell = run_push_script()
    tag = "abc1234-run123"

    assert code == 0
    assert any(
        command.startswith(
            f"docker build --platform linux/amd64 --provenance=false "
            f"--build-arg SERVER_VERSION=abc1234 -t {IMAGE}:{tag} ."
        )
        for command in shell.commands
    )
    assert f"docker tag {IMAGE}:{tag} {REGISTRY}/{IMAGE}:{tag}" in shell.commands
    assert f"docker push {REGISTRY}/{IMAGE}:{tag}" in shell.commands
    assert (
        f"docker buildx imagetools create --prefer-index=false "
        f"--tag {REGISTRY}/{IMAGE}:latest {REGISTRY}/{IMAGE}:{tag}"
    ) in shell.commands
    assert "Push complete!" in shell.output


def test_failed_push_prevents_latest_promotion():
    """A failed run-tagged push stops before updating ECR latest."""
    code, shell = run_push_script({"docker push ": (1, "")})

    assert code == 1
    assert "Docker push failed." in shell.output
    assert any(command.startswith("docker push ") for command in shell.commands)
    assert not any(
        command.startswith("docker buildx imagetools create ")
        for command in shell.commands
    )
    assert "Push complete!" not in shell.output


def test_failed_latest_promotion_fails_without_success_message():
    """A failed buildx promotion reports partial push and exits nonzero."""
    code, shell = run_push_script({"docker buildx ": (1, "")})

    assert code == 1
    assert any(
        line.startswith("Failed to update ECR latest; the run-tagged image ")
        and line.endswith("was pushed, but ECR latest was not updated.")
        for line in shell.output
    )
    assert "Push complete!" not in shell.output


def test_failed_login_and_tag_stop_before_push():
    """Login and tag failures also abort before pushing or promoting latest."""
    for prefix in ("docker login ", "docker tag "):
        code, shell = run_push_script({prefix: (1, "")})

        assert code == 1
        assert not any(
            command.startswith(("docker push ", "docker buildx imagetools create "))
            for command in shell.commands
        )
