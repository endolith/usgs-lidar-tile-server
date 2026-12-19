import importlib.util
from pathlib import Path


GRID_METHODS = ["min", "max", "idw", "mean", "count", "stdev"]


def load_script(generator):
    """Load the direct test script under a distinct name after the offline cache is ready."""
    script_path = Path(__file__).resolve().parents[1] / "test_multiple_methods.py"
    spec = importlib.util.spec_from_file_location(
        "direct_test_multiple_methods", script_path
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_all_methods_succeeds_when_every_method_returns_data(
    generator, tmp_path, monkeypatch
):
    script = load_script(generator)
    calls = []

    def fake_generate_tile(method, zoom, x, y):
        calls.append((method, zoom, x, y))
        return b"jpeg-bytes", "image/jpeg", 200

    monkeypatch.setattr(script, "generate_tile", fake_generate_tile)
    monkeypatch.chdir(tmp_path)

    assert script.main() == 0
    assert [call[0] for call in calls] == GRID_METHODS
    assert all(call[1:] == (18, 77154, 98583) for call in calls)
    for method in GRID_METHODS:
        assert (tmp_path / f"direct_test_tile_{method}.jpg").read_bytes() == b"jpeg-bytes"


def test_all_methods_fails_and_continues_when_a_method_returns_no_data(
    generator, tmp_path, monkeypatch, capsys
):
    script = load_script(generator)
    calls = []

    def fake_generate_tile(method, zoom, x, y):
        calls.append(method)
        if method == "max":
            return None, "NO_DATA", 200
        return b"jpeg-bytes", "image/jpeg", 200

    monkeypatch.setattr(script, "generate_tile", fake_generate_tile)
    monkeypatch.chdir(tmp_path)

    assert script.main() == 1
    assert calls == GRID_METHODS
    assert "max: no tile data returned" in capsys.readouterr().out
    assert not (tmp_path / "direct_test_tile_max.jpg").exists()


def test_all_methods_fails_when_a_method_raises(generator, tmp_path, monkeypatch):
    script = load_script(generator)
    calls = []

    def fake_generate_tile(method, zoom, x, y):
        calls.append(method)
        if method == "idw":
            raise RuntimeError("PDAL failed")
        return b"jpeg-bytes", "image/jpeg", 200

    monkeypatch.setattr(script, "generate_tile", fake_generate_tile)
    monkeypatch.chdir(tmp_path)

    assert script.main() == 1
    assert calls == GRID_METHODS
