"""Tests for the local Compose smoke-test bucket guard."""

import json
import os
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
BASH = Path("/bin/bash")


def load_compose():
    """Load the repository Compose file with anchors resolved."""
    return yaml.safe_load((ROOT / "docker-compose.yml").read_text())


def run_guard(bucket, *command, rie=None):
    """Run the Compose guard with a chosen S3_BUCKET_NAME."""
    # Compose unescapes $$ to $ before passing the entrypoint to the container.
    guard = [
        part.replace("$$", "$")
        for part in load_compose()["x-test-bucket-guard"]
    ]
    env = os.environ.copy()
    env.pop("LAMBDA_RIE", None)
    if rie is not None:
        env["LAMBDA_RIE"] = str(rie)
    env["S3_BUCKET_NAME"] = bucket
    return subprocess.run(
        [*guard, *command],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.skipif(not BASH.exists(), reason="Compose guard requires /bin/bash")
@pytest.mark.parametrize(
    "bucket",
    [
        "endolith-usgs-lidar-tiles",
        " endolith-usgs-lidar-tiles ",
        "\tENDOLITH-USGS-LIDAR-TILES\n",
        "\u00a0endolith-usgs-lidar-tiles\u00a0",
        "",
        "   ",
        "\t\n",
    ],
)
def test_compose_guard_rejects_production_and_blank_buckets(bucket):
    """The Compose guard rejects production names even with surrounding whitespace."""
    result = run_guard(bucket, "/bin/true")

    assert result.returncode == 1
    assert "ERROR: S3_BUCKET_NAME must name a non-production test bucket." in result.stderr


@pytest.mark.skipif(not BASH.exists(), reason="Compose guard requires /bin/bash")
@pytest.mark.parametrize(
    "bucket, expected",
    [
        ("test-bucket", "test-bucket"),
        ("  test-bucket  ", "test-bucket"),
        ("\tTest-Bucket\n", "Test-Bucket"),
        ("\u00a0test-bucket\u00a0", "test-bucket"),
    ],
)
def test_compose_guard_forwards_trimmed_bucket(bucket, expected):
    """Allowed bucket names are trimmed before the command sees them."""
    result = run_guard(
        bucket,
        BASH,
        "-c",
        'printf "%s" "$S3_BUCKET_NAME"',
    )

    assert result.returncode == 0
    assert result.stdout == expected


def test_compose_lambda_repeats_dockerfile_command():
    """Compose overrides the image CMD when entrypoint is set."""
    compose = load_compose()
    lambda_service = compose["services"]["lambda"]
    dockerfile_cmd = next(
        json.loads(line.removeprefix("CMD "))
        for line in (ROOT / "Dockerfile").read_text().splitlines()
        if line.startswith("CMD ")
    )

    assert lambda_service["entrypoint"] == compose["x-test-bucket-guard"]
    assert lambda_service["command"] == dockerfile_cmd


@pytest.mark.skipif(not BASH.exists(), reason="Compose guard requires /bin/bash")
def test_compose_guard_executes_lambda_rie(tmp_path):
    """LAMBDA_RIE wraps the Lambda command and sees the trimmed bucket name."""
    rie = tmp_path / "aws-lambda-rie"
    rie.write_text('#!/bin/sh\nprintf "%s|%s" "$S3_BUCKET_NAME" "$*"\n')
    rie.chmod(0o755)

    result = run_guard("  test-bucket  ", "/bin/echo", "event", rie=rie)

    assert result.returncode == 0
    assert result.stdout == "test-bucket|/bin/echo event"


@pytest.mark.skipif(not BASH.exists(), reason="Compose guard requires /bin/bash")
@pytest.mark.parametrize("mode", ["missing", "not-executable"])
def test_compose_guard_rejects_unusable_lambda_rie(tmp_path, mode):
    """A configured LAMBDA_RIE must point to an executable binary."""
    rie = tmp_path / "aws-lambda-rie"
    if mode == "not-executable":
        rie.write_text("#!/bin/sh\n")
        rie.chmod(0o644)

    result = run_guard("test-bucket", "/bin/true", rie=rie)

    assert result.returncode == 1
    assert "ERROR: LAMBDA_RIE does not point to an executable RIE binary." in result.stderr


def test_compose_lambda_mounts_local_rie():
    """The Compose Lambda service uses the RIE installed for local testing."""
    lambda_service = load_compose()["services"]["lambda"]

    assert "LAMBDA_RIE=/aws-lambda/aws-lambda-rie" in lambda_service["environment"]
    assert any(
        volume.endswith("/.aws-lambda-rie:/aws-lambda:ro")
        for volume in lambda_service["volumes"]
    )


def test_compose_lambda_binds_loopback_and_requires_scoped_credentials():
    """Compose limits RIE to localhost and hands off test-scoped credentials."""
    lambda_service = load_compose()["services"]["lambda"]
    environment = lambda_service["environment"]

    assert lambda_service["ports"] == ["127.0.0.1:9000:8080"]
    assert any(
        entry.startswith("CLOUDFRONT_DOMAIN=${CLOUDFRONT_DOMAIN:?")
        for entry in environment
    )
    assert any(
        entry.startswith("AWS_ACCESS_KEY_ID=${AWS_ACCESS_KEY_ID:?")
        for entry in environment
    )
    assert any(
        entry.startswith("AWS_SECRET_ACCESS_KEY=${AWS_SECRET_ACCESS_KEY:?")
        for entry in environment
    )
    assert "AWS_SESSION_TOKEN=${AWS_SESSION_TOKEN:-}" in environment
