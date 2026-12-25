import re
import sys


def test_unsupported_grid_method_is_rejected_before_generation(
    generator, monkeypatch
):
    import local_tile_server

    def fail_if_called(*args, **kwargs):
        raise AssertionError("generate_tile should not run for an invalid method")

    monkeypatch.setattr(local_tile_server, "generate_tile", fail_if_called)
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

    monkeypatch.setattr(local_tile_server, "generate_tile", fail_generation)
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


def test_local_server_enables_threaded_requests(generator, monkeypatch):
    import local_tile_server

    captured = {}
    monkeypatch.setattr(
        local_tile_server.app, "run", lambda **kwargs: captured.update(kwargs)
    )
    monkeypatch.setattr(sys, "argv", ["local_tile_server.py", "--port", "5001"])

    local_tile_server.main()

    assert captured["threaded"] is True


def test_failed_tile_is_cached_briefly_before_retry(generator, monkeypatch):
    import local_tile_server

    calls = []

    def fail_generation(*args, **kwargs):
        calls.append(args)
        raise RuntimeError("boom")

    monkeypatch.setattr(local_tile_server, "generate_tile", fail_generation)
    local_tile_server._failures.clear()
    now = [1000.0]
    monkeypatch.setattr(local_tile_server.time, "monotonic", lambda: now[0])
    client = local_tile_server.app.test_client()

    assert client.get("/min/18/2/2.jpg").status_code == 500
    assert client.get("/min/18/2/2.jpg").status_code == 500
    assert len(calls) == 1

    now[0] += local_tile_server.FAILURE_CACHE_SECONDS + 1
    assert client.get("/min/18/2/2.jpg").status_code == 500
    assert len(calls) == 2
    local_tile_server._failures.clear()


def _join_results(threads, results, timeout=5):
    for thread in threads:
        thread.join(timeout)
        assert not thread.is_alive()
    return results


def test_concurrent_requests_for_same_tile_serialize_generation(
    generator, monkeypatch
):
    """Two requests for one tile cannot generate at the same time."""
    import threading
    import time

    import local_tile_server

    local_tile_server._failures.clear()
    local_tile_server._tile_locks.clear()
    started = threading.Event()
    second_started = threading.Event()
    release = threading.Event()
    calls = []
    active = [0]
    max_active = [0]
    guard = threading.Lock()
    results = []

    def generate_tile(*args):
        with guard:
            calls.append(args)
            active[0] += 1
            max_active[0] = max(max_active[0], active[0])
        started.set()
        assert release.wait(2)
        with guard:
            active[0] -= 1
        return b"tile", "image/jpeg", 200

    def request(url, mark_started=None):
        if mark_started is not None:
            mark_started.set()
        response = local_tile_server.app.test_client().get(url)
        results.append(response.status_code)

    monkeypatch.setattr(local_tile_server, "generate_tile", generate_tile)
    first = threading.Thread(
        target=request, args=("/min/18/3/3.jpg",)
    )
    second = threading.Thread(
        target=request, args=("/min/18/3/3.jpg", second_started)
    )
    try:
        first.start()
        assert started.wait(2)
        second.start()
        assert second_started.wait(2)
        time.sleep(0.1)
        assert max_active[0] == 1
        release.set()
        _join_results([first, second], results)
    finally:
        release.set()
        for thread in (first, second):
            if thread.is_alive():
                thread.join(2)
        local_tile_server._failures.clear()
        local_tile_server._tile_locks.clear()

    assert results == [200, 200]
    assert len(calls) == 2
    assert max_active[0] == 1


def test_concurrent_requests_for_different_tiles_generate_in_parallel(
    generator, monkeypatch
):
    """Per-tile locking still allows different tiles to generate concurrently."""
    import threading

    import local_tile_server

    local_tile_server._failures.clear()
    local_tile_server._tile_locks.clear()
    barrier = threading.Barrier(2, timeout=2)
    results = []

    def generate_tile(*args):
        barrier.wait()
        return b"tile", "image/jpeg", 200

    def request(url):
        response = local_tile_server.app.test_client().get(url)
        results.append(response.status_code)

    monkeypatch.setattr(local_tile_server, "generate_tile", generate_tile)
    threads = [
        threading.Thread(target=request, args=("/min/18/3/3.jpg",)),
        threading.Thread(target=request, args=("/min/18/3/4.jpg",)),
    ]
    try:
        for thread in threads:
            thread.start()
        _join_results(threads, results)
    finally:
        for thread in threads:
            if thread.is_alive():
                thread.join(2)
        local_tile_server._failures.clear()
        local_tile_server._tile_locks.clear()

    assert results == [200, 200]


def test_waiting_request_reuses_failure_after_acquiring_tile_lock(
    generator, monkeypatch
):
    """A request waiting on a failed generation gets the cached failure."""
    import threading
    import time

    import local_tile_server

    local_tile_server._failures.clear()
    local_tile_server._tile_locks.clear()
    started = threading.Event()
    second_started = threading.Event()
    release = threading.Event()
    calls = []
    results = []

    def fail_generation(*args):
        calls.append(args)
        started.set()
        assert release.wait(2)
        raise RuntimeError("boom")

    def request(mark_started=None):
        if mark_started is not None:
            mark_started.set()
        response = local_tile_server.app.test_client().get("/min/18/3/5.jpg")
        results.append(response.status_code)

    monkeypatch.setattr(local_tile_server, "generate_tile", fail_generation)
    first = threading.Thread(target=request)
    second = threading.Thread(target=request, args=(second_started,))
    try:
        first.start()
        assert started.wait(2)
        second.start()
        assert second_started.wait(2)
        time.sleep(0.1)
        release.set()
        _join_results([first, second], results)
    finally:
        release.set()
        for thread in (first, second):
            if thread.is_alive():
                thread.join(2)
        local_tile_server._failures.clear()
        local_tile_server._tile_locks.clear()

    assert results == [500, 500]
    assert len(calls) == 1
