"""Tests for the local Lambda smoke-test bucket and container guards."""

import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import test_lambda_local as smoke_test


@pytest.mark.parametrize(
    "value",
    [
        None,
        "",
        "   ",
        "\t\n",
        "\u00a0",
        " endolith-usgs-lidar-tiles ",
        "\tENDOLITH-USGS-LIDAR-TILES\n",
        "\u00a0endolith-usgs-lidar-tiles\u00a0",
    ],
)
def test_require_test_bucket_rejects_missing_blank_and_production(
    monkeypatch, value
):
    """Missing, blank, padded, and case-variant production names are refused."""
    if value is None:
        monkeypatch.delenv("S3_BUCKET_NAME", raising=False)
    else:
        monkeypatch.setenv("S3_BUCKET_NAME", value)

    with pytest.raises(SystemExit):
        smoke_test.require_test_bucket()


@pytest.mark.parametrize(
    "value, expected",
    [
        ("test-bucket", "test-bucket"),
        ("  Test-Bucket  ", "Test-Bucket"),
        ("\u00a0test-bucket\u00a0", "test-bucket"),
    ],
)
def test_require_test_bucket_returns_normalized_bucket(monkeypatch, value, expected):
    """Accepted test buckets are returned after matching the handler's strip()."""
    monkeypatch.setenv("S3_BUCKET_NAME", value)

    assert smoke_test.require_test_bucket() == expected


def test_rejected_bucket_prevents_container_verification(monkeypatch):
    """The production-bucket check stops before Docker or Lambda invocation."""
    monkeypatch.setenv("S3_BUCKET_NAME", "endolith-usgs-lidar-tiles")

    def fail_if_called(*args, **kwargs):
        raise AssertionError(
            "container verification must not run with a rejected bucket"
        )

    monkeypatch.setattr(
        smoke_test, "verify_container_bucket", fail_if_called
    )

    with pytest.raises(SystemExit):
        smoke_test.test_lambda_local()


def _fake_docker(monkeypatch, ps_stdout="", inspect_stdout=None, inspect_error=None):
    """Replace subprocess.run with a docker ps/inspect stub."""
    calls = []

    def run(args, **kwargs):
        calls.append(args)
        if args[:2] == ["docker", "ps"]:
            return subprocess.CompletedProcess(args, 0, ps_stdout, "")
        if args[:2] == ["docker", "inspect"]:
            if inspect_error is not None:
                return subprocess.CompletedProcess(args, 1, "", inspect_error)
            return subprocess.CompletedProcess(args, 0, inspect_stdout, "")
        raise AssertionError(f"unexpected docker invocation: {args}")

    monkeypatch.setattr(smoke_test.subprocess, "run", run)
    return calls


def _inspect_env(entries):
    return json.dumps({
        "State": {"Running": True},
        "Config": {"Env": entries},
        "NetworkSettings": {
            "Ports": {
                "8080/tcp": [
                    {"HostIp": "127.0.0.1", "HostPort": "9000"},
                ],
            },
        },
    })


def test_verify_container_bucket_accepts_matching_test_bucket(monkeypatch):
    """Matching test bucket and CloudFront domain allow the smoke test to proceed."""
    _fake_docker(
        monkeypatch,
        ps_stdout="container-1\n",
        inspect_stdout=_inspect_env([
            "S3_BUCKET_NAME=test-bucket",
            "CLOUDFRONT_DOMAIN=example.cloudfront.net",
        ]),
    )

    assert smoke_test.verify_container_bucket("test-bucket") == (
        "container-1",
        8080,
    )


@pytest.mark.parametrize(
    "ps_stdout, inspect_stdout, inspect_error, message",
    [
        ("", None, None, "No running Docker container"),
        ("one\ntwo\n", None, None, "Multiple Docker containers"),
        ("c1\n", "not-json", None, "invalid JSON"),
        ("c1\n", "{}", None, "invalid running state"),
        ("c1\n", _inspect_env([]), None, "does not set S3_BUCKET_NAME"),
        (
            "c1\n",
            _inspect_env(["S3_BUCKET_NAME=other-bucket", "CLOUDFRONT_DOMAIN=x"]),
            None,
            "configured for 'test-bucket'",
        ),
        (
            "c1\n",
            _inspect_env([
                "S3_BUCKET_NAME=endolith-usgs-lidar-tiles",
                "CLOUDFRONT_DOMAIN=x",
            ]),
            None,
            "configured for 'test-bucket'",
        ),
        (
            "c1\n",
            _inspect_env(["S3_BUCKET_NAME=test-bucket"]),
            None,
            "does not set CLOUDFRONT_DOMAIN",
        ),
        (
            "c1\n",
            None,
            "docker inspect failed",
            "docker inspect failed",
        ),
    ],
)
def test_verify_container_bucket_rejects_unverifiable_runtime(
    monkeypatch, ps_stdout, inspect_stdout, inspect_error, message
):
    """The client refuses when it cannot prove the target container's setup."""
    _fake_docker(
        monkeypatch,
        ps_stdout=ps_stdout,
        inspect_stdout=inspect_stdout,
        inspect_error=inspect_error,
    )

    with pytest.raises(SystemExit, match=message):
        smoke_test.verify_container_bucket("test-bucket")


def test_missing_docker_cli_is_actionable(monkeypatch):
    """A missing Docker CLI is reported before any requests are attempted."""
    def missing(*args, **kwargs):
        raise FileNotFoundError("docker")

    monkeypatch.setattr(smoke_test.subprocess, "run", missing)

    with pytest.raises(SystemExit, match="Could not run docker ps"):
        smoke_test.verify_container_bucket("test-bucket")


def test_container_check_failure_prevents_invocation(monkeypatch):
    """A failed endpoint-container check stops before any Lambda invocation."""
    monkeypatch.setenv("S3_BUCKET_NAME", "test-bucket")

    def fail_check(bucket):
        raise SystemExit("container mismatch")

    def fail_if_called(*args, **kwargs):
        raise AssertionError("Lambda invocation must not run when verification fails")

    monkeypatch.setattr(smoke_test, "verify_container_bucket", fail_check)
    monkeypatch.setattr(smoke_test, "invoke_lambda", fail_if_called)

    with pytest.raises(SystemExit, match="container mismatch"):
        smoke_test.test_lambda_local()


def test_windows_launcher_normalizes_and_forwards_bucket():
    """The batch launcher uses the handler's strip() and forwards by name."""
    text = (ROOT / "test_lambda.bat").read_text()

    assert "os.environ.get('S3_BUCKET_NAME', '').strip()" in text
    run_line = next(
        line for line in text.splitlines() if line.startswith("docker run -d ")
    )
    assert "-e S3_BUCKET_NAME " in run_line
    assert "-e S3_BUCKET_NAME=" not in run_line
