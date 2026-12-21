"""Tests for the local Lambda helper scripts and smoke-test guardrails."""

import base64
import importlib.util
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
ROOT = Path(__file__).resolve().parents[1]
GRID_METHODS = ("min", "max", "idw", "mean", "count", "stdev")
LOCALHOST_PORTS = {
    "8080/tcp": [
        {"HostIp": "0.0.0.0", "HostPort": "9000"},
        {"HostIp": "::", "HostPort": "9000"},
    ]
}


def load_local_lambda_module():
    """Load the root smoke-test script without running its main entry point."""
    spec = importlib.util.spec_from_file_location(
        "test_lambda_local_under_test", ROOT / "test_lambda_local.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


local_lambda = load_local_lambda_module()


class FakeResponse:
    """Minimal requests.Response stand-in for smoke-test validation."""

    def __init__(self, status_code=200, payload=None, text="", json_error=None):
        self.status_code = status_code
        self.payload = payload
        self.text = text or (json.dumps(payload) if payload is not None else "")
        self.json_error = json_error

    def json(self):
        """Return the configured payload or raise the configured JSON error."""
        if self.json_error is not None:
            raise self.json_error
        return self.payload


def tile_response(data=b"tile-bytes"):
    """Build a successful base64-encoded tile invocation response."""
    return FakeResponse(
        payload={
            "statusCode": 200,
            "isBase64Encoded": True,
            "body": base64.b64encode(data).decode("ascii"),
            "headers": {},
        }
    )


def nodata_response():
    """Build a successful no-data redirect invocation response."""
    return FakeResponse(
        payload={
            "statusCode": 302,
            "headers": {"Location": "https://example.test/no-data.jpg"},
        }
    )


def valid_responses(data=b"tile-bytes"):
    """Build one successful response for each local smoke-test request."""
    return [tile_response(data) for _ in GRID_METHODS] + [nodata_response()]


@pytest.fixture
def smoke_env(monkeypatch, tmp_path):
    """Patch the bucket checks and run smoke-test writes inside tmp_path."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(local_lambda, "require_test_bucket", lambda: "test-bucket")
    verify_bucket = Mock(return_value=("verified-container", 8080))
    invoke = Mock()
    monkeypatch.setattr(local_lambda, "verify_container_bucket", verify_bucket)
    monkeypatch.setattr(local_lambda, "invoke_lambda", invoke)
    return SimpleNamespace(bucket=verify_bucket, invoke=invoke)


@pytest.mark.parametrize("script_name", ["test_lambda.bat", "push_to_ecr.bat"])
def test_bat_helpers_share_checked_dirty_version_convention(script_name):
    """Windows build helpers reject Git failures and mark dirty images."""
    text = (ROOT / script_name).read_text(encoding="utf-8")

    assert "git rev-parse --short HEAD >nul 2>&1" in text
    assert "ERROR: git rev-parse --short HEAD failed." in text
    assert text.count('git status --porcelain >"%GIT_STATUS_FILE%" 2>nul') == 1
    assert "ERROR: git status --porcelain failed." in text
    assert 'if defined GIT_DIRTY set "SERVER_VERSION=%SERVER_VERSION%-dirty"' in text
    assert "--build-arg SERVER_VERSION=%SERVER_VERSION%" in text
    assert "GIT_COMMIT" not in text


def test_test_lambda_bat_binds_loopback_after_git_checks():
    """The helper checks Git metadata before replacing a container, on loopback."""
    text = (ROOT / "test_lambda.bat").read_text(encoding="utf-8")
    run_line = next(
        line for line in text.splitlines() if line.startswith("docker run -d ")
    )

    assert text.index("git status --porcelain >") < text.index(
        "docker stop lidar-tile-generator-container"
    )
    assert "-p 127.0.0.1:9000:8080" in run_line
    assert "-p 9000:8080" not in text


def test_test_lambda_bat_forwards_credentials_by_name():
    """The Windows helper forwards credentials without putting their values in args."""
    text = (ROOT / "test_lambda.bat").read_text(encoding="utf-8")
    run_line = next(
        line for line in text.splitlines() if line.startswith("docker run -d ")
    )

    assert 'set "AWS_SESSION_TOKEN_ARGS=-e AWS_SESSION_TOKEN="' in text
    assert (
        'if defined AWS_SESSION_TOKEN set '
        '"AWS_SESSION_TOKEN_ARGS=-e AWS_SESSION_TOKEN"'
    ) in text
    assert "%AWS_SESSION_TOKEN_ARGS%" in run_line
    assert "-e AWS_SESSION_TOKEN=" not in run_line
    for variable in (
        "AWS_ACCESS_KEY_ID",
        "AWS_SECRET_ACCESS_KEY",
        "CLOUDFRONT_DOMAIN",
        "S3_BUCKET_NAME",
    ):
        assert f"-e {variable} " in run_line
        assert f"-e {variable}=" not in run_line
    for variable in (
        "AWS_ACCESS_KEY_ID",
        "AWS_SECRET_ACCESS_KEY",
        "AWS_SESSION_TOKEN",
        "CLOUDFRONT_DOMAIN",
        "S3_BUCKET_NAME",
    ):
        assert f"%{variable}%" not in run_line


def test_test_lambda_bat_propagates_build_start_and_smoke_failures():
    """The helper exits nonzero for each failed stage and logs failed smoke tests."""
    text = (ROOT / "test_lambda.bat").read_text(encoding="utf-8")

    build = text.index("docker build --platform")
    assert build < text.index("ERROR: Docker build failed.", build)
    run = text.index("docker run -d --name lidar-tile-generator-container", build)
    assert run < text.index("ERROR: Failed to start the Lambda container.", run)
    smoke = text.index("python test_lambda_local.py", run)
    assert smoke < text.index('set "TEST_EXIT=%ERRORLEVEL%"', smoke)
    logs = text.index("docker logs lidar-tile-generator-container", smoke)
    assert logs < text.index('if not "%TEST_EXIT%"=="0"', logs)
    assert text.index("exit /b %TEST_EXIT%", logs) < text.index(
        "Testing complete!", logs
    )


def test_inspect_container_reads_running_state_and_environment(monkeypatch):
    """Container inspection reads the running state, environment, and ports."""
    details = {
        "State": {"Running": True},
        "Config": {"Env": ["PATH=/bin", "S3_BUCKET_NAME=test-bucket"]},
        "NetworkSettings": {"Ports": LOCALHOST_PORTS},
    }
    completed = SimpleNamespace(
        returncode=0, stdout=json.dumps(details), stderr=""
    )
    run = Mock(return_value=completed)
    monkeypatch.setattr(local_lambda.subprocess, "run", run)

    inspection = local_lambda.inspect_container("abc123")

    assert inspection == local_lambda.ContainerInspection(
        True, ["PATH=/bin", "S3_BUCKET_NAME=test-bucket"], LOCALHOST_PORTS
    )
    args, kwargs = run.call_args
    assert args[0] == [
        "docker",
        "inspect",
        "--format",
        "{{json .}}",
        "abc123",
    ]
    assert kwargs == {"capture_output": True, "text": True, "check": False}


def test_inspect_container_reports_missing_docker(monkeypatch):
    """A missing Docker CLI produces an actionable smoke-test error."""

    def fail(*args, **kwargs):
        raise FileNotFoundError("docker")

    monkeypatch.setattr(local_lambda.subprocess, "run", fail)

    with pytest.raises(SystemExit, match="Could not run docker inspect"):
        local_lambda.inspect_container("abc123")


def inspect_payload(**overrides):
    """Build a valid docker inspect response, replacing selected top-level keys."""
    details = {
        "State": {"Running": True},
        "Config": {"Env": ["PATH=/bin"]},
        "NetworkSettings": {"Ports": LOCALHOST_PORTS},
    }
    details.update(overrides)
    return json.dumps(details)


@pytest.mark.parametrize(
    "completed, expected",
    [
        (
            SimpleNamespace(returncode=1, stdout="", stderr="No such container"),
            "No such container",
        ),
        (
            SimpleNamespace(returncode=0, stdout="true not json", stderr=""),
            "invalid JSON",
        ),
        (
            SimpleNamespace(
                returncode=0,
                stdout=inspect_payload(Config={"Env": {"PATH": "/bin"}}),
                stderr="",
            ),
            "environment list",
        ),
        (
            SimpleNamespace(
                returncode=0,
                stdout=inspect_payload(State={"Running": "maybe"}),
                stderr="",
            ),
            "invalid running state",
        ),
        (
            SimpleNamespace(returncode=0, stdout="[]", stderr=""),
            "unexpected output",
        ),
        (
            SimpleNamespace(
                returncode=0,
                stdout=inspect_payload(NetworkSettings={"Ports": []}),
                stderr="",
            ),
            "port mapping object",
        ),
    ],
)
def test_inspect_container_rejects_invalid_docker_output(
    monkeypatch, completed, expected
):
    """Failed or malformed docker inspect output stops the smoke test."""
    monkeypatch.setattr(local_lambda.subprocess, "run", Mock(return_value=completed))

    with pytest.raises(SystemExit, match=expected):
        local_lambda.inspect_container("abc123")


def test_find_endpoint_container_uses_published_port(monkeypatch):
    """Endpoint discovery finds the container publishing the smoke-test port."""
    completed = SimpleNamespace(returncode=0, stdout="abc123\n", stderr="")
    run = Mock(return_value=completed)
    monkeypatch.setattr(local_lambda.subprocess, "run", run)

    assert local_lambda.find_endpoint_container() == "abc123"
    args, kwargs = run.call_args
    assert args[0] == [
        "docker",
        "ps",
        "--no-trunc",
        "--filter",
        "publish=9000",
        "--format",
        "{{.ID}}",
    ]
    assert kwargs == {"capture_output": True, "text": True, "check": False}


@pytest.mark.parametrize(
    "stdout, expected",
    [
        ("", "No running Docker container publishes port 9000"),
        ("abc123\ndef456\n", "Multiple Docker containers publish port 9000"),
    ],
)
def test_find_endpoint_container_rejects_missing_or_ambiguous_endpoint(
    monkeypatch, stdout, expected
):
    """Missing or ambiguous endpoint owners stop the smoke test."""
    completed = SimpleNamespace(returncode=0, stdout=stdout, stderr="")
    monkeypatch.setattr(
        local_lambda.subprocess, "run", Mock(return_value=completed)
    )

    with pytest.raises(SystemExit, match=expected):
        local_lambda.find_endpoint_container()


@pytest.mark.parametrize(
    "ports",
    [
        {
            "8080/tcp": [
                {"HostIp": "127.0.0.1", "HostPort": "9000"},
            ]
        },
        {
            "8080/tcp": [
                {"HostIp": "::1", "HostPort": "9000"},
            ]
        },
        {
            "8080/tcp": [
                {"HostIp": "", "HostPort": "9000"},
            ]
        },
        {
            "8080/tcp": [
                {"HostIp": "0.0.0.0", "HostPort": "9000"},
                {"HostIp": "::", "HostPort": "9000"},
            ]
        },
    ],
)
def test_endpoint_container_port_accepts_localhost_bindings(ports):
    """Published bindings that accept localhost connections expose the port."""
    assert local_lambda.endpoint_container_port(ports, "abc123") == 8080


def test_endpoint_container_port_rejects_non_loopback_binding():
    """A binding on only a remote IP does not serve http://localhost:9000."""
    ports = {
        "8080/tcp": [
            {"HostIp": "192.168.1.100", "HostPort": "9000"},
        ]
    }

    with pytest.raises(SystemExit, match="does not serve http://localhost:9000"):
        local_lambda.endpoint_container_port(ports, "abc123")


@pytest.mark.parametrize(
    "ports, expected",
    [
        ({}, "does not publish TCP port 9000"),
        (
            {"8080/tcp": [{"HostIp": "127.0.0.1", "HostPort": "8081"}]},
            "does not publish TCP port 9000",
        ),
        (
            {"8080/udp": [{"HostIp": "127.0.0.1", "HostPort": "9000"}]},
            "does not publish TCP port 9000",
        ),
        (
            {
                "8080/tcp": [{"HostIp": "127.0.0.1", "HostPort": "9000"}],
                "9000/tcp": [{"HostIp": "127.0.0.1", "HostPort": "9000"}],
            },
            "multiple container ports",
        ),
    ],
)
def test_endpoint_container_port_rejects_missing_or_ambiguous_bindings(
    ports, expected
):
    """Published ports must identify one TCP container port unambiguously."""
    with pytest.raises(SystemExit, match=expected):
        local_lambda.endpoint_container_port(ports, "abc123")


def test_verify_container_bucket_accepts_matching_bucket(monkeypatch):
    """A container pointed at the same test bucket passes verification."""
    monkeypatch.setattr(
        local_lambda, "find_endpoint_container", lambda: "abc123"
    )
    monkeypatch.setattr(
        local_lambda,
        "inspect_container",
        lambda container_id: local_lambda.ContainerInspection(
            True,
            [
                "PATH=/bin",
                "S3_BUCKET_NAME=test-bucket",
                "CLOUDFRONT_DOMAIN=example.cloudfront.net",
            ],
            LOCALHOST_PORTS,
        ),
    )

    assert local_lambda.verify_container_bucket("test-bucket") == ("abc123", 8080)


def test_verify_container_bucket_accepts_padded_bucket(monkeypatch):
    """Surrounding whitespace in the container env matches the handler's strip."""
    monkeypatch.setattr(
        local_lambda, "find_endpoint_container", lambda: "abc123"
    )
    monkeypatch.setattr(
        local_lambda,
        "inspect_container",
        lambda container_id: local_lambda.ContainerInspection(
            True,
            [
                "S3_BUCKET_NAME= test-bucket ",
                "CLOUDFRONT_DOMAIN=example.cloudfront.net",
            ],
            LOCALHOST_PORTS,
        ),
    )

    assert local_lambda.verify_container_bucket("test-bucket") == ("abc123", 8080)


def test_verify_container_bucket_rejects_stopped_container(monkeypatch):
    """A stopped endpoint container cannot be accepted as verified."""
    monkeypatch.setattr(
        local_lambda, "find_endpoint_container", lambda: "abc123"
    )
    monkeypatch.setattr(
        local_lambda,
        "inspect_container",
        lambda container_id: local_lambda.ContainerInspection(
            False, ["S3_BUCKET_NAME=test-bucket"], {}
        ),
    )

    with pytest.raises(SystemExit, match="is not running"):
        local_lambda.verify_container_bucket("test-bucket")


def test_verify_container_bucket_rejects_remote_only_binding(monkeypatch):
    """An endpoint bound only to a remote IP cannot be invoked at localhost."""
    monkeypatch.setattr(
        local_lambda, "find_endpoint_container", lambda: "abc123"
    )
    monkeypatch.setattr(
        local_lambda,
        "inspect_container",
        lambda container_id: local_lambda.ContainerInspection(
            True,
            ["S3_BUCKET_NAME=test-bucket"],
            {"8080/tcp": [{"HostIp": "192.168.1.100", "HostPort": "9000"}]},
        ),
    )

    with pytest.raises(SystemExit, match="192.168.1.100"):
        local_lambda.verify_container_bucket("test-bucket")


@pytest.mark.parametrize(
    "entries, expected",
    [
        (["PATH=/bin"], "does not set S3_BUCKET_NAME"),
        (
            ["S3_BUCKET_NAME=other-test-bucket"],
            "S3_BUCKET_NAME='other-test-bucket'",
        ),
    ],
)
def test_verify_container_bucket_rejects_missing_or_different_bucket(
    monkeypatch, entries, expected
):
    """The smoke test refuses a container without the expected isolated bucket."""
    monkeypatch.setattr(
        local_lambda, "find_endpoint_container", lambda: "abc123"
    )
    monkeypatch.setattr(
        local_lambda,
        "inspect_container",
        lambda container_id: local_lambda.ContainerInspection(
            True, entries, LOCALHOST_PORTS
        ),
    )

    with pytest.raises(SystemExit, match=expected):
        local_lambda.verify_container_bucket("test-bucket")


def test_verify_container_bucket_rejects_missing_cloudfront_domain(monkeypatch):
    """A container without CLOUDFRONT_DOMAIN cannot test the no-data redirect."""
    monkeypatch.setattr(
        local_lambda, "find_endpoint_container", lambda: "abc123"
    )
    monkeypatch.setattr(
        local_lambda,
        "inspect_container",
        lambda container_id: local_lambda.ContainerInspection(
            True,
            ["S3_BUCKET_NAME=test-bucket"],
            LOCALHOST_PORTS,
        ),
    )

    with pytest.raises(SystemExit, match="CLOUDFRONT_DOMAIN"):
        local_lambda.verify_container_bucket("test-bucket")


def test_invoke_lambda_runs_inside_verified_container(monkeypatch):
    """Invocation targets the verified container ID, not a host-published port."""
    event = {"httpMethod": "GET", "path": "/idw/18/0/0.jpg"}
    payload = {"status_code": 200, "text": json.dumps({"statusCode": 200})}
    completed = SimpleNamespace(
        returncode=0, stdout=json.dumps(payload), stderr=""
    )
    run = Mock(return_value=completed)
    monkeypatch.setattr(local_lambda.subprocess, "run", run)

    response = local_lambda.invoke_lambda("abc123", 8080, event)

    assert response.status_code == 200
    assert response.json() == {"statusCode": 200}
    args, kwargs = run.call_args
    assert args[0] == [
        "docker",
        "exec",
        "-i",
        "abc123",
        "python",
        "-c",
        local_lambda.INVOCATION_CLIENT.replace(
            "{timeout}", str(local_lambda.INVOCATION_TIMEOUT)
        ),
        "8080",
    ]
    assert kwargs == {
        "input": json.dumps(event),
        "capture_output": True,
        "text": True,
        "timeout": local_lambda.INVOCATION_TIMEOUT + 10,
        "check": False,
    }


def test_invoke_lambda_reports_container_connection_failure(monkeypatch):
    """An in-container connection failure stops the smoke test with details."""
    completed = SimpleNamespace(
        returncode=2, stdout="", stderr="ConnectionRefusedError: refused"
    )
    monkeypatch.setattr(
        local_lambda.subprocess, "run", Mock(return_value=completed)
    )

    with pytest.raises(SystemExit, match="Could not connect to the Lambda"):
        local_lambda.invoke_lambda("abc123", 8080, {})


def test_invoke_lambda_reports_missing_docker(monkeypatch):
    """A missing Docker CLI produces an actionable invocation error."""

    def fail(*args, **kwargs):
        raise FileNotFoundError("docker")

    monkeypatch.setattr(local_lambda.subprocess, "run", fail)

    with pytest.raises(SystemExit, match="Could not run docker exec"):
        local_lambda.invoke_lambda("abc123", 8080, {})


def test_invoke_lambda_reports_timeout(monkeypatch):
    """A timed-out docker exec produces an actionable invocation error."""
    monkeypatch.setattr(
        local_lambda.subprocess,
        "run",
        Mock(side_effect=local_lambda.subprocess.TimeoutExpired("docker", 310)),
    )

    with pytest.raises(SystemExit, match="Timed out"):
        local_lambda.invoke_lambda("abc123", 8080, {})


@pytest.mark.parametrize(
    "completed, expected",
    [
        (
            SimpleNamespace(returncode=1, stdout="", stderr="No such container"),
            "Could not invoke the Lambda inside verified container",
        ),
        (
            SimpleNamespace(returncode=0, stdout="not json", stderr=""),
            "invalid Lambda invocation output",
        ),
        (
            SimpleNamespace(returncode=0, stdout="[]", stderr=""),
            "did not return an HTTP status",
        ),
        (
            SimpleNamespace(
                returncode=0, stdout='{"status_code": 200}', stderr=""
            ),
            "did not return an HTTP status",
        ),
    ],
)
def test_invoke_lambda_rejects_failed_or_malformed_output(
    monkeypatch, completed, expected
):
    """Docker exec failures and malformed outputs stop the smoke test."""
    monkeypatch.setattr(
        local_lambda.subprocess, "run", Mock(return_value=completed)
    )

    with pytest.raises(SystemExit, match=expected):
        local_lambda.invoke_lambda("abc123", 8080, {})


def test_validate_lambda_response_accepts_expected_status():
    """A matching Lambda status returns the parsed response without an error."""
    payload = {"statusCode": 200, "body": "tile"}
    result, error = local_lambda.validate_lambda_response(
        FakeResponse(payload=payload), 200
    )

    assert result == payload
    assert error is None


@pytest.mark.parametrize(
    "response, expected_status, expected_error",
    [
        (
            FakeResponse(status_code=500, text="boom"),
            200,
            "HTTP 500: boom",
        ),
        (
            FakeResponse(json_error=ValueError("bad json")),
            200,
            "not valid JSON",
        ),
        (
            FakeResponse(payload=["not", "an", "object"]),
            200,
            "not a JSON object",
        ),
        (
            FakeResponse(payload={"statusCode": 302}),
            200,
            "expected Lambda statusCode 200, got 302",
        ),
    ],
)
def test_validate_lambda_response_rejects_failed_or_malformed_responses(
    response, expected_status, expected_error
):
    """HTTP, JSON, and Lambda status errors become validation messages."""
    result, error = local_lambda.validate_lambda_response(response, expected_status)

    assert result is None
    assert expected_error in error


def test_main_returns_zero_when_all_smoke_tests_succeed(
    monkeypatch, smoke_env, tmp_path
):
    """Successful tile and redirect responses produce an exit status of zero."""
    responses = valid_responses(b"tile-data")
    smoke_env.invoke.side_effect = responses

    assert local_lambda.main() == 0
    smoke_env.bucket.assert_called_once_with("test-bucket")
    assert smoke_env.invoke.call_count == len(GRID_METHODS) + 1
    assert [
        call.args[2]["pathParameters"]["grid_method"]
        for call in smoke_env.invoke.call_args_list
    ] == [*GRID_METHODS, "idw"]
    assert all(
        call.args[:2] == ("verified-container", 8080)
        for call in smoke_env.invoke.call_args_list
    )
    for method in GRID_METHODS:
        tile_file = tmp_path / f"test_lambda_tile_{method}.jpg"
        assert tile_file.read_bytes() == b"tile-data"


def test_main_stops_when_verified_container_invocation_fails(
    monkeypatch, smoke_env, tmp_path, capsys
):
    """An invocation failure stops later requests and reports the failure."""
    smoke_env.invoke.side_effect = [
        valid_responses(b"tile-data")[0],
        SystemExit(
            "Could not invoke the Lambda inside verified container "
            "'verified-container'. Docker reported: No such container"
        ),
    ]

    assert local_lambda.main() == 1
    assert smoke_env.invoke.call_count == 2
    output = capsys.readouterr().out
    assert "1 of 7 Lambda smoke tests failed" in output
    assert "No such container" in output


def test_main_returns_one_when_a_request_returns_wrong_status(
    monkeypatch, smoke_env, capsys
):
    """A failed invocation makes the smoke test exit nonzero and reports it."""
    responses = valid_responses()
    responses[0] = FakeResponse(payload={"statusCode": 500, "body": "failure"})
    smoke_env.invoke.side_effect = responses

    assert local_lambda.main() == 1
    output = capsys.readouterr().out
    assert "1 of 7 Lambda smoke tests failed" in output
    assert "expected Lambda statusCode 200, got 500" in output


@pytest.mark.parametrize(
    "index, bad_payload, expected_reason",
    [
        (
            0,
            {"statusCode": 200, "isBase64Encoded": False, "body": ""},
            "expected a base64-encoded tile response",
        ),
        (
            0,
            {"statusCode": 200, "isBase64Encoded": True, "body": "!!!"},
            "invalid base64 tile response",
        ),
        (
            6,
            {"statusCode": 302, "headers": {}},
            "expected a Location header",
        ),
    ],
)
def test_main_returns_one_for_malformed_lambda_payloads(
    monkeypatch, smoke_env, capsys, index, bad_payload, expected_reason
):
    """Missing tiles or redirect locations fail the smoke test."""
    responses = valid_responses()
    responses[index] = FakeResponse(payload=bad_payload)
    smoke_env.invoke.side_effect = responses

    assert local_lambda.main() == 1
    assert expected_reason in capsys.readouterr().out


def test_main_returns_one_and_prints_bash_hint_when_connection_fails(
    monkeypatch, smoke_env, capsys
):
    """Connection failures use the documented Bash credential setup in the hint."""
    smoke_env.invoke.side_effect = SystemExit(
        "Could not connect to the Lambda function inside verified container "
        "'verified-container': ConnectionRefusedError: down"
    )

    assert local_lambda.main() == 1
    assert smoke_env.invoke.call_count == 1
    output = capsys.readouterr().out
    assert '$HOME/.aws-lambda-rie:/aws-lambda' in output
    assert "-e AWS_SESSION_TOKEN" in output
    assert "$env:USERPROFILE" not in output
    assert ".aws:/root/.aws" not in output
