import importlib.util
import subprocess
from pathlib import Path

import pytest


MODULE_PATH = Path(__file__).resolve().parents[1] / "test_lambda_local.py"


@pytest.fixture
def lambda_local(monkeypatch):
    spec = importlib.util.spec_from_file_location("test_lambda_local", MODULE_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.delenv("LAMBDA_CONTAINER_NAME", raising=False)
    return module


def completed(stdout="", stderr="", returncode=0):
    return subprocess.CompletedProcess([], returncode, stdout=stdout, stderr=stderr)


def test_validate_test_bucket_rejects_missing_or_production_host_bucket(
        lambda_local, monkeypatch):
    calls = []
    monkeypatch.setattr(
        lambda_local.subprocess, "run",
        lambda *args, **kwargs: calls.append((args, kwargs)))

    monkeypatch.delenv("S3_BUCKET_NAME", raising=False)
    assert not lambda_local.validate_test_bucket()

    monkeypatch.setenv("S3_BUCKET_NAME", "endolith-usgs-lidar-tiles")
    assert not lambda_local.validate_test_bucket()
    assert calls == []


def test_validate_test_bucket_accepts_matching_container_bucket(
        lambda_local, monkeypatch):
    monkeypatch.setenv("S3_BUCKET_NAME", "my-test-bucket")
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append((cmd, kwargs))
        return completed(stdout="my-test-bucket\n")

    monkeypatch.setattr(lambda_local.subprocess, "run", fake_run)

    assert lambda_local.validate_test_bucket()
    assert calls == [(
        ["docker", "exec", "lidar-tile-generator-container",
         "printenv", "S3_BUCKET_NAME"],
        {"capture_output": True, "text": True, "check": False},
    )]


def test_validate_test_bucket_uses_container_name_override(
        lambda_local, monkeypatch):
    monkeypatch.setenv("S3_BUCKET_NAME", "my-test-bucket")
    monkeypatch.setenv("LAMBDA_CONTAINER_NAME", "custom-container")
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        return completed(stdout="my-test-bucket\n")

    monkeypatch.setattr(lambda_local.subprocess, "run", fake_run)

    assert lambda_local.validate_test_bucket()
    assert calls[0][:3] == ["docker", "exec", "custom-container"]

    lambda_local.validate_test_bucket(container_name="explicit-container")
    assert calls[1][:3] == ["docker", "exec", "explicit-container"]


def test_validate_test_bucket_rejects_mismatched_container_bucket(
        lambda_local, monkeypatch):
    monkeypatch.setenv("S3_BUCKET_NAME", "my-test-bucket")
    monkeypatch.setattr(
        lambda_local.subprocess, "run",
        lambda *args, **kwargs: completed(stdout="other-bucket\n"))

    assert not lambda_local.validate_test_bucket()


def test_validate_test_bucket_rejects_production_or_empty_container_bucket(
        lambda_local, monkeypatch):
    monkeypatch.setenv("S3_BUCKET_NAME", "my-test-bucket")

    monkeypatch.setattr(
        lambda_local.subprocess, "run",
        lambda *args, **kwargs: completed(stdout="endolith-usgs-lidar-tiles\n"))
    assert not lambda_local.validate_test_bucket()

    monkeypatch.setattr(
        lambda_local.subprocess, "run",
        lambda *args, **kwargs: completed(stdout="\n"))
    assert not lambda_local.validate_test_bucket()


def test_validate_test_bucket_rejects_container_errors(
        lambda_local, monkeypatch):
    monkeypatch.setenv("S3_BUCKET_NAME", "my-test-bucket")

    monkeypatch.setattr(
        lambda_local.subprocess, "run",
        lambda *args, **kwargs: completed(
            stderr="No such container", returncode=1))
    assert not lambda_local.validate_test_bucket()

    def raise_oserror(*args, **kwargs):
        raise FileNotFoundError("docker not found")

    monkeypatch.setattr(lambda_local.subprocess, "run", raise_oserror)
    assert not lambda_local.validate_test_bucket()


class FakeResponse:
    def __init__(self, status_code, payload=None):
        self.status_code = status_code
        self._payload = payload or {}
        self.text = str(self._payload)

    def json(self):
        return self._payload


def test_lambda_local_reports_event_failures(lambda_local, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(lambda_local, "validate_test_bucket", lambda: True)
    statuses = iter([200, 500])

    def fake_post(*args, **kwargs):
        status = next(statuses)
        if status == 200:
            return FakeResponse(200, {"statusCode": 200, "body": "unexpected"})
        return FakeResponse(500, {"message": "boom"})

    monkeypatch.setattr(lambda_local.requests, "post", fake_post)

    assert not lambda_local.test_lambda_local()
    assert not any(tmp_path.glob("test_lambda_tile_*.jpg"))


def test_lambda_local_succeeds_for_redirect_and_base64(
        lambda_local, monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(lambda_local, "validate_test_bucket", lambda: True)
    calls = []

    def fake_post(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            return FakeResponse(200, {"statusCode": 302, "headers": {}})
        return FakeResponse(200, {
            "statusCode": 200,
            "isBase64Encoded": True,
            "body": "dGlsZQ==",
        })

    monkeypatch.setattr(lambda_local.requests, "post", fake_post)

    assert lambda_local.test_lambda_local()
    assert len(calls) == 7
    assert (tmp_path / "test_lambda_tile_max.jpg").read_bytes() == b"tile"
    assert not (tmp_path / "test_lambda_tile_min.jpg").exists()
