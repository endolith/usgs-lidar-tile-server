"""Run the tile pipeline behind a local Flask server for iD Editor."""

import argparse
import atexit
import io
import logging
import multiprocessing
import os
import time

# lidar_tile_generator builds an S3 client at import time and requires
# SERVER_VERSION when embedding EXIF metadata. Default both before importing it
# so local runs do not need AWS region or deployment environment variables.
os.environ.setdefault('AWS_DEFAULT_REGION', 'us-east-1')
os.environ.setdefault('SERVER_VERSION', 'local')

from flask import Flask, Response, send_file, send_from_directory
from werkzeug.exceptions import HTTPException

from lidar_tile_generator import ERROR_HEADERS, TILE_HEADERS, generate_tile

APP_DIR = os.path.dirname(os.path.abspath(__file__))
STATIC_DIR = os.path.join(APP_DIR, 'public')
NO_DATA_FILE = os.path.join(STATIC_DIR, 'no_data.jpg')

app = Flask(__name__)
logger = logging.getLogger(__name__)

# Rendering changes should be visible immediately; disable browser caching even
# though the deployed tile server caches rendered tiles for 24 hours.
LOCAL_TILE_HEADERS = {**TILE_HEADERS, 'Cache-Control': 'no-store'}
LOCAL_ERROR_HEADERS = {**ERROR_HEADERS, 'Cache-Control': 'no-store'}

# Keep in sync with the grid methods exercised by lidar_tile_generator's CLI.
SUPPORTED_GRID_METHODS = frozenset(
    {'min', 'max', 'mean', 'idw', 'count', 'stdev'})

# iD Editor retries a tile that errored almost immediately; remember failures
# briefly so repeated requests fail fast instead of re-running the pipeline.
FAILURE_CACHE_SECONDS = 60
_failures = {}


def _worker_main(conn):
    """Serve tile requests in a separate process.

    A tile pipeline crash (native library fault, or the whole process being
    killed under memory pressure) then kills only this worker, which the
    parent reports as a tile error instead of the HTTP server disappearing.
    """
    while True:
        try:
            request = conn.recv()
        except EOFError:
            return
        if request is None:
            return
        grid_method, zoom, x, y = request
        try:
            conn.send((generate_tile(grid_method, zoom, x, y), None))
        except Exception as error:
            logger.error(
                "Tile generation failed for %s/%s/%s/%s",
                grid_method, zoom, x, y, exc_info=True)
            conn.send((None, f"{type(error).__name__}: {error}"))


class TileWorker:
    """Lazily started worker process that is replaced after a hard crash."""

    def __init__(self):
        self._process = None
        self._conn = None

    def _start(self):
        context = multiprocessing.get_context('spawn')
        parent_conn, child_conn = context.Pipe()
        process = context.Process(target=_worker_main, args=(child_conn,),
                                  daemon=True)
        process.start()
        child_conn.close()
        self._process = process
        self._conn = parent_conn

    def _discard(self):
        process, self._process = self._process, None
        self._conn = None
        if process is not None:
            process.join(timeout=5)
            if process.is_alive():
                process.kill()

    def generate(self, grid_method, zoom, x, y):
        if self._process is None or not self._process.is_alive():
            self._discard()
            self._start()
        try:
            self._conn.send((grid_method, zoom, x, y))
            result, error = self._conn.recv()
        except (EOFError, BrokenPipeError, ConnectionResetError, OSError) as crash:
            # The worker died mid-request; fail this tile and let the next
            # request start a fresh worker.
            self._discard()
            raise RuntimeError(
                f"tile worker process died while generating "
                f"{grid_method}/{zoom}/{x}/{y}") from crash
        if error is not None:
            raise RuntimeError(error)
        return result

    def close(self):
        if self._conn is not None:
            try:
                self._conn.send(None)
            except OSError:
                pass
        process, self._process = self._process, None
        self._conn = None
        if process is not None:
            process.join(timeout=5)
            if process.is_alive():
                process.kill()


_worker = TileWorker()
atexit.register(_worker.close)


def send_static_file(filename):
    response = send_from_directory(STATIC_DIR, filename)
    response.headers['Cache-Control'] = 'no-store'
    return response


@app.route('/')
def index():
    return send_static_file('index.html')


@app.route('/<path:filename>')
def serve_static_file(filename):
    return send_static_file(filename)


@app.route('/<string:grid_method>/<int:zoom>/<int:x>/<int:y>.jpg')
def serve_tile(grid_method, zoom, x, y):
    if grid_method not in SUPPORTED_GRID_METHODS:
        return Response(
            f"Unsupported grid method: {grid_method}. "
            f"Supported methods: {', '.join(sorted(SUPPORTED_GRID_METHODS))}.",
            status=400,
            mimetype='text/plain',
            headers=LOCAL_ERROR_HEADERS,
        )

    key = (grid_method, zoom, x, y)
    now = time.monotonic()
    if _failures.get(key, 0) > now:
        return Response(
            "Internal server error.",
            status=500,
            mimetype='text/plain',
            headers=LOCAL_ERROR_HEADERS,
        )
    try:
        tile_data, content_type, status_code = _worker.generate(
            grid_method, zoom, x, y)
    except Exception:
        failed_at = time.monotonic()
        _failures[key] = failed_at + FAILURE_CACHE_SECONDS
        if len(_failures) > 500:
            for expired in [k for k, until in _failures.items()
                            if until <= failed_at]:
                del _failures[expired]
        raise

    if tile_data is None:
        if content_type == 'NO_DATA':
            response = send_file(NO_DATA_FILE, mimetype='image/jpeg')
            response.headers.update(LOCAL_TILE_HEADERS)
            return response
        return Response(
            content_type,
            status=status_code,
            mimetype='text/plain',
            headers=LOCAL_ERROR_HEADERS,
        )

    response = send_file(io.BytesIO(tile_data), mimetype=content_type)
    response.headers.update(LOCAL_TILE_HEADERS)
    return response


@app.errorhandler(Exception)
def handle_unexpected_error(error):
    if isinstance(error, HTTPException):
        # Routing and static-file lookups use HTTPException for expected client
        # errors such as 404 and 405; preserve them instead of returning 500.
        response = error.get_response()
        response.headers.update(LOCAL_ERROR_HEADERS)
        return response
    logger.error(
        "Unhandled error while serving tile",
        exc_info=(type(error), error, error.__traceback__),
    )
    return Response(
        "Internal server error.",
        status=500,
        mimetype='text/plain',
        headers=LOCAL_ERROR_HEADERS,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--host', default='0.0.0.0',
                        help='Address to listen on (default: all interfaces)')
    parser.add_argument('--port', type=int, default=5000,
                        help='Port to listen on (default: 5000)')
    parser.add_argument('--cert',
                        help='TLS certificate file (requires --key)')
    parser.add_argument('--key',
                        help='TLS private key file (requires --cert)')
    args = parser.parse_args()

    if bool(args.cert) != bool(args.key):
        parser.error('--cert and --key must be used together')

    ssl_context = (args.cert, args.key) if args.cert else None
    # The generator publishes cached JPEGs non-atomically, so threaded Flask
    # requests could serve a partially written image to another request.
    # Tile generation runs in one worker process for the same reason: it keeps
    # the pipeline's memory footprint and any native crash out of the server.
    app.run(host=args.host, port=args.port, ssl_context=ssl_context,
            threaded=False)


if __name__ == '__main__':
    main()
