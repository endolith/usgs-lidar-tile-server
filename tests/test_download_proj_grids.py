import sys

import pytest

import download_proj_grids as dpg


class FakeResponse:
    def __init__(self, payload=b"", error=None):
        self.payload = payload
        self.error = error

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, size=-1):
        if self.error is not None:
            raise self.error
        payload, self.payload = self.payload, b""
        return payload


def run_main(monkeypatch, tmp_path, urlopen, expected_size):
    monkeypatch.setattr(dpg, "PROJ_GRIDS", {"grid.tif": expected_size})
    monkeypatch.setattr(dpg.urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(
        sys, "argv",
        ["download_proj_grids.py", "--proj-dir", str(tmp_path)])
    return dpg.main()


@pytest.mark.parametrize("failure", ["connect", "read"])
def test_network_timeout_is_reported_as_download_error(
        monkeypatch, tmp_path, capsys, failure):
    """Network timeouts become a clean error and leave no partial grid."""
    def fake_urlopen(*args, **kwargs):
        if failure == "connect":
            raise TimeoutError("connection timed out")
        return FakeResponse(error=TimeoutError("read timed out"))

    assert run_main(monkeypatch, tmp_path, fake_urlopen, 4) == 1
    err = capsys.readouterr().err
    assert "error:" in err
    assert "timed out" in err
    assert not (tmp_path / "grid.tif").exists()
    assert not (tmp_path / "grid.tif.part").exists()


def test_proj_grids_include_asvd02_geoid_models():
    """American Samoa conversions have the geoid grids PROJ selects."""
    assert {"us_noaa_g2012bs0.tif", "us_noaa_g2009s01.tif"} <= set(dpg.PROJ_GRIDS)


def test_truncated_download_fails_and_removes_partial(
        monkeypatch, tmp_path, capsys):
    """A truncated grid fails the size check and cleans up the partial file."""
    def fake_urlopen(*args, **kwargs):
        return FakeResponse(payload=b"1234")

    assert run_main(monkeypatch, tmp_path, fake_urlopen, 10) == 1
    err = capsys.readouterr().err
    assert "expected 10 bytes but got 4" in err
    assert not (tmp_path / "grid.tif").exists()
    assert not (tmp_path / "grid.tif.part").exists()


def test_filesystem_timeout_propagates_instead_of_being_reported_as_download(
        monkeypatch, tmp_path, capsys):
    """Local filesystem errors propagate instead of looking like CDN errors."""
    def fake_urlopen(*args, **kwargs):
        return FakeResponse(payload=b"1234")

    def fail_replace(src, dst):
        raise TimeoutError("write timed out")

    monkeypatch.setattr(dpg.os, "replace", fail_replace)
    with pytest.raises(TimeoutError, match="write timed out"):
        run_main(monkeypatch, tmp_path, fake_urlopen, 4)
    assert "error:" not in capsys.readouterr().err
