import re
import sys


def test_unsupported_grid_method_is_rejected_before_generation(
    generator, monkeypatch
):
    import local_tile_server

    def fail_if_called(*args, **kwargs):
        raise AssertionError("generate_tile should not run for an invalid method")

    monkeypatch.setattr(local_tile_server._worker, "generate", fail_if_called)
    client = local_tile_server.app.test_client()

    response = client.get("/bogus/18/1/1.jpg")

    assert response.status_code == 400
    assert response.mimetype == "text/plain"
    assert b"Unsupported grid method: bogus." in response.data


def test_generator_exceptions_return_local_error_response(
    generator, monkeypatch, caplog
):
    """Unexpected tile failures should be logged and use the documented text 500."""
    import local_tile_server

    def fail_generation(*args, **kwargs):
        raise PermissionError("cached JPEG is unreadable")

    monkeypatch.setattr(local_tile_server._worker, "generate", fail_generation)
    monkeypatch.setattr(local_tile_server, "_failures", {})
    client = local_tile_server.app.test_client()

    response = client.get("/min/18/1/1.jpg")

    assert response.status_code == 500
    assert response.mimetype == "text/plain"
    assert response.data == b"Internal server error."
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["Access-Control-Allow-Origin"] == "*"
    assert "PermissionError" in caplog.text


def test_missing_static_file_returns_404_with_local_headers(generator):
    import local_tile_server

    client = local_tile_server.app.test_client()

    response = client.get("/missing.jpg")

    assert response.status_code == 404
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["Access-Control-Allow-Origin"] == "*"


def test_disallowed_static_method_returns_405_with_local_headers(generator):
    import local_tile_server

    client = local_tile_server.app.test_client()

    response = client.post("/index.html")

    assert response.status_code == 405
    assert "GET" in response.headers["Allow"]
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["Access-Control-Allow-Origin"] == "*"


def test_root_serves_index_and_its_static_assets(generator):
    import local_tile_server

    client = local_tile_server.app.test_client()

    response = client.get("/")

    assert response.status_code == 200
    assert response.mimetype == "text/html"
    assert response.headers["Cache-Control"] == "no-store"
    local_images = [
        src
        for src in re.findall(r'<img src="([^"]+)"', response.get_data(as_text=True))
        if "://" not in src and not src.startswith("/")
    ]
    assert "usgs-hillshade-statue-of-liberty.jpg" in local_images
    for filename in [*local_images, "no_data.jpg"]:
        image = client.get(f"/{filename}")
        assert image.status_code == 200
        assert image.mimetype == "image/jpeg"
        assert image.headers["Cache-Control"] == "no-store"


def test_local_server_disables_threading(generator, monkeypatch):
    import local_tile_server

    captured = {}
    monkeypatch.setattr(
        local_tile_server.app, "run", lambda **kwargs: captured.update(kwargs)
    )
    monkeypatch.setattr(sys, "argv", ["local_tile_server.py", "--port", "5001"])

    local_tile_server.main()

    assert captured["threaded"] is False


def test_dead_tile_worker_raises_instead_of_hanging(generator):
    """A killed worker must surface as an error and leave the server able to restart it."""
    import local_tile_server

    class DeadPipe:
        def send(self, *args):
            pass

        def recv(self):
            raise EOFError

    class RunningProcess:
        def is_alive(self):
            return True

        def join(self, timeout=None):
            pass

        def kill(self):
            pass

    worker = local_tile_server.TileWorker()
    worker._process = RunningProcess()
    worker._conn = DeadPipe()

    try:
        worker.generate("min", 18, 1, 1)
    except RuntimeError as error:
        assert "tile worker process died" in str(error)
    else:
        raise AssertionError("expected RuntimeError")

    assert worker._process is None
    assert worker._conn is None


def test_failed_tile_is_cached_briefly_before_retry(generator, monkeypatch):
    import local_tile_server

    calls = []
    now = [1000.0]

    def fail_generation(*args, **kwargs):
        calls.append(args)
        now[0] += local_tile_server.FAILURE_CACHE_SECONDS + 5
        raise RuntimeError("boom")

    monkeypatch.setattr(local_tile_server._worker, "generate", fail_generation)
    monkeypatch.setattr(local_tile_server, "_failures", {})
    monkeypatch.setattr(local_tile_server.time, "monotonic", lambda: now[0])
    client = local_tile_server.app.test_client()

    assert client.get("/min/18/2/2.jpg").status_code == 500
    assert now[0] == 1065.0
    assert client.get("/min/18/2/2.jpg").status_code == 500
    assert len(calls) == 1

    # The hold starts when generation fails, not when it began.
    now[0] = 1124.0
    assert client.get("/min/18/2/2.jpg").status_code == 500
    assert len(calls) == 1
    now[0] = 1126.0
    assert client.get("/min/18/2/2.jpg").status_code == 500
    assert len(calls) == 2
