import logging
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path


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


def test_worker_main_serves_result_and_logs_exception(
    generator, monkeypatch, caplog
):
    """The worker loop replies normally and logs generator tracebacks."""
    import local_tile_server

    class FakeConnection:
        def __init__(self, requests):
            self.requests = list(requests)
            self.sent = []

        def recv(self):
            return self.requests.pop(0)

        def send(self, message):
            self.sent.append(message)

    calls = []

    def generate_tile(grid_method, zoom, x, y):
        calls.append((grid_method, zoom, x, y))
        if len(calls) == 1:
            return b"jpeg-bytes", "image/jpeg", 200
        raise PermissionError("cached JPEG is unreadable")

    monkeypatch.setattr(local_tile_server, "generate_tile", generate_tile)
    conn = FakeConnection([("min", 18, 1, 1), ("min", 18, 1, 2), None])

    with caplog.at_level(logging.ERROR):
        local_tile_server._worker_main(conn)

    assert conn.sent == [
        ((b"jpeg-bytes", "image/jpeg", 200), None),
        (None, "PermissionError: cached JPEG is unreadable"),
    ]
    assert "min/18/1/2" in caplog.text
    assert "Traceback" in caplog.text
    assert "PermissionError: cached JPEG is unreadable" in caplog.text


def test_tile_worker_returns_tile_then_replaces_dead_process(generator):
    """TileWorker serves through its process and recovers after a kill."""
    import local_tile_server

    cache_file = Path("min/18/987/654.jpg")
    cache_file.parent.mkdir(parents=True, exist_ok=True)
    cache_file.write_bytes(b"cached-jpeg")
    worker = local_tile_server.TileWorker()

    def generate_with_timeout():
        pool = ThreadPoolExecutor(max_workers=1)
        future = pool.submit(worker.generate, "min", 18, 987, 654)
        try:
            return future.result(timeout=60)
        except BaseException:
            worker.close()
            raise
        finally:
            pool.shutdown(wait=True, cancel_futures=True)

    try:
        assert generate_with_timeout() == (b"cached-jpeg", "image/jpeg", 200)
        first_process = worker._process
        first_pid = first_process.pid
        first_process.kill()
        first_process.join(timeout=10)
        assert not first_process.is_alive()

        assert generate_with_timeout() == (b"cached-jpeg", "image/jpeg", 200)
        assert worker._process.pid != first_pid
    finally:
        worker.close()
        cache_file.unlink(missing_ok=True)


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
