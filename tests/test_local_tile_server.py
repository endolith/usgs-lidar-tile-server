import sys


def test_unsupported_grid_method_is_rejected_before_generation(
    generator, monkeypatch
):
    import local_tile_server

    def fail_if_called(*args, **kwargs):
        raise AssertionError("generate_tile should not run for an invalid method")

    monkeypatch.setattr(local_tile_server, "generate_tile", fail_if_called)
    client = local_tile_server.app.test_client()

    for url in ("/bogus/18/1/1.jpg", "/tiles/bogus/18/1/1.jpg"):
        response = client.get(url)

        assert response.status_code == 400
        assert response.mimetype == "text/plain"
        assert b"Unsupported grid method: bogus." in response.data


def test_local_server_disables_threading(generator, monkeypatch):
    import local_tile_server

    captured = {}
    monkeypatch.setattr(
        local_tile_server.app, "run", lambda **kwargs: captured.update(kwargs)
    )
    monkeypatch.setattr(sys, "argv", ["local_tile_server.py", "--port", "5001"])

    local_tile_server.main()

    assert captured["threaded"] is False
