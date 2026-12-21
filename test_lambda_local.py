#!/usr/bin/env python3
"""
Test script for local Lambda testing with Runtime Interface Emulator
"""

import base64
import binascii
import json
import os
import subprocess
import sys
from dataclasses import dataclass

PRODUCTION_BUCKET = "endolith-usgs-lidar-tiles"
ENDPOINT_HOST = "localhost"
ENDPOINT_PORT = 9000
INVOCATION_TIMEOUT = 300
LOOPBACK_BINDING_HOSTS = frozenset({"127.0.0.1", "::1", "0.0.0.0", "::", ""})
INVOCATION_CLIENT = """
import json
import sys
from http.client import HTTPConnection, HTTPException

port = int(sys.argv[1])
event = sys.stdin.buffer.read()
connection = HTTPConnection("127.0.0.1", port, timeout={timeout})
try:
    connection.request(
        "POST",
        "/2015-03-31/functions/function/invocations",
        body=event,
        headers={"Content-Type": "application/json"},
    )
    response = connection.getresponse()
    status_code = response.status
    text = response.read().decode("utf-8", "replace")
except (OSError, HTTPException) as error:
    sys.stderr.write(f"{type(error).__name__}: {error}")
    sys.exit(2)
finally:
    connection.close()
sys.stdout.write(json.dumps({"status_code": status_code, "text": text}))
"""


@dataclass(frozen=True)
class ContainerInspection:
    """Running state, environment, and published port mappings of a container."""

    running: bool
    env: list
    ports: dict


@dataclass(frozen=True)
class InvocationResponse:
    """HTTP status and body returned by an invocation inside a Docker container."""

    status_code: int
    text: str

    def json(self):
        """Parse the invocation body as JSON."""
        return json.loads(self.text)


def require_test_bucket():
    """Require an explicit non-production bucket before invoking the Lambda."""
    bucket = os.environ.get("S3_BUCKET_NAME", "").strip()
    if not bucket:
        raise SystemExit(
            "S3_BUCKET_NAME is not set. Export it (or set $env:S3_BUCKET_NAME "
            "on Windows) to a non-production test bucket before running this "
            "smoke test.")
    if bucket.lower() == PRODUCTION_BUCKET:
        raise SystemExit(
            f"Refusing to run smoke tests against the production bucket "
            f"{PRODUCTION_BUCKET!r}. Set S3_BUCKET_NAME to a test bucket.")
    return bucket


def _run_docker(args, purpose):
    """Run a Docker CLI query and turn failures into actionable smoke-test errors."""
    try:
        result = subprocess.run(
            ["docker", *args],
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError as exc:
        raise SystemExit(
            f"Could not run docker {args[0]} to {purpose}. Install Docker and "
            "start the Lambda container before running this smoke test.") from exc

    if result.returncode != 0:
        details = result.stderr.strip() or result.stdout.strip() or (
            f"docker {args[0]} exited with status {result.returncode}")
        raise SystemExit(
            f"Could not run docker {args[0]} to {purpose}. Docker reported: "
            f"{details}")
    return result


def find_endpoint_container():
    """Return the single running Docker container publishing the endpoint port."""
    result = _run_docker(
        [
            "ps",
            "--no-trunc",
            "--filter",
            f"publish={ENDPOINT_PORT}",
            "--format",
            "{{.ID}}",
        ],
        f"find the container publishing port {ENDPOINT_PORT}",
    )
    container_ids = list(dict.fromkeys(
        line.strip() for line in result.stdout.splitlines() if line.strip()
    ))
    if not container_ids:
        raise SystemExit(
            f"No running Docker container publishes port {ENDPOINT_PORT}. "
            "Start one with test_lambda.bat, docker compose up lambda, or the "
            "documented docker run command before running this smoke test.")
    if len(container_ids) > 1:
        raise SystemExit(
            f"Multiple Docker containers publish port {ENDPOINT_PORT}: "
            f"{', '.join(container_ids)}. Stop extras so the smoke test can "
            "verify the container receiving its requests.")
    return container_ids[0]


def inspect_container(container_id):
    """Return the running state, environment, and port mappings of a container."""
    result = _run_docker(
        [
            "inspect",
            "--format",
            "{{json .}}",
            container_id,
        ],
        f"inspect container {container_id!r}",
    )
    try:
        details = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise SystemExit(
            "docker inspect returned invalid JSON for container "
            f"{container_id!r}: {exc}") from exc
    if not isinstance(details, dict):
        raise SystemExit(
            f"docker inspect returned unexpected output for container "
            f"{container_id!r}: expected a JSON object")

    state = details.get("State")
    running = state.get("Running") if isinstance(state, dict) else None
    if not isinstance(running, bool):
        raise SystemExit(
            f"docker inspect returned an invalid running state for container "
            f"{container_id!r}: {running!r}")

    config = details.get("Config")
    env_entries = config.get("Env") if isinstance(config, dict) else None
    if not isinstance(env_entries, list):
        raise SystemExit(
            "docker inspect did not return an environment list for container "
            f"{container_id!r}.")

    network = details.get("NetworkSettings")
    if not isinstance(network, dict):
        raise SystemExit(
            "docker inspect did not return a port mapping object for container "
            f"{container_id!r}.")
    ports = network.get("Ports")
    if ports is None:
        ports = {}
    if not isinstance(ports, dict):
        raise SystemExit(
            "docker inspect did not return a port mapping object for container "
            f"{container_id!r}.")
    return ContainerInspection(running, env_entries, ports)


def endpoint_container_port(ports, container_id):
    """Return the TCP container port published on the local endpoint port."""
    matches = {}
    for container_port, bindings in ports.items():
        if not isinstance(container_port, str) or not container_port.endswith(
            "/tcp"
        ):
            continue
        try:
            port_number = int(container_port.split("/", 1)[0])
        except ValueError:
            continue
        if not isinstance(bindings, list):
            continue
        for binding in bindings:
            if not isinstance(binding, dict):
                continue
            if str(binding.get("HostPort", "")) != str(ENDPOINT_PORT):
                continue
            host_ip = str(binding.get("HostIp", ""))
            matches.setdefault(port_number, set()).add(host_ip)

    if not matches:
        raise SystemExit(
            f"Container {container_id!r} does not publish TCP port "
            f"{ENDPOINT_PORT} for http://{ENDPOINT_HOST}:{ENDPOINT_PORT}. "
            "Publish it with -p 9000:8080 before running this smoke test.")
    if len(matches) > 1:
        raise SystemExit(
            f"Container {container_id!r} publishes port {ENDPOINT_PORT} to "
            f"multiple container ports: "
            f"{', '.join(str(port) for port in sorted(matches))}. Publish "
            "only the Lambda endpoint before running this smoke test.")

    container_port, host_ips = next(iter(matches.items()))
    if not host_ips & LOOPBACK_BINDING_HOSTS:
        addresses = ", ".join(sorted(host_ips)) or "an unknown address"
        raise SystemExit(
            f"Container {container_id!r} publishes port {ENDPOINT_PORT} only "
            f"on {addresses}, which does not serve "
            f"http://{ENDPOINT_HOST}:{ENDPOINT_PORT}. Publish it on "
            "localhost/loopback (for example -p 9000:8080) before running "
            "this smoke test.")
    return container_port


def verify_container_bucket(expected_bucket):
    """Require the endpoint's container to run with the isolated test bucket."""
    container_id = find_endpoint_container()
    inspection = inspect_container(container_id)
    if not inspection.running:
        raise SystemExit(
            f"Container {container_id!r} publishing port {ENDPOINT_PORT} is not "
            "running. Restart it before running this smoke test.")
    container_port = endpoint_container_port(inspection.ports, container_id)

    container_bucket = None
    for entry in inspection.env:
        if isinstance(entry, str) and entry.startswith("S3_BUCKET_NAME="):
            container_bucket = entry.split("=", 1)[1]

    if container_bucket is None:
        raise SystemExit(
            f"Container {container_id!r} does not set S3_BUCKET_NAME, so "
            "this smoke test cannot confirm it uses the test bucket "
            f"{expected_bucket!r}. Restart the container with the same "
            "S3_BUCKET_NAME as this shell.")
    # The handler strips S3_BUCKET_NAME before selecting a bucket, so read the
    # container's value the same way instead of rejecting padded env values.
    container_bucket = container_bucket.strip()
    if container_bucket != expected_bucket:
        raise SystemExit(
            f"Container {container_id!r} uses "
            f"S3_BUCKET_NAME={container_bucket!r}, but this smoke test is "
            f"configured for {expected_bucket!r}. Restart the container with "
            "the same S3_BUCKET_NAME as this shell.")
    container_domain = None
    for entry in inspection.env:
        if isinstance(entry, str) and entry.startswith("CLOUDFRONT_DOMAIN="):
            container_domain = entry.split("=", 1)[1]
    if not (container_domain or "").strip():
        raise SystemExit(
            f"Container {container_id!r} does not set CLOUDFRONT_DOMAIN. "
            "Restart it with a CloudFront domain so the no-data smoke test "
            "receives a redirect instead of a server error.")
    return container_id, container_port


def invoke_lambda(container_id, container_port, event):
    """Invoke the Lambda inside the verified container, bypassing its host port."""
    script = INVOCATION_CLIENT.replace("{timeout}", str(INVOCATION_TIMEOUT))
    try:
        result = subprocess.run(
            [
                "docker",
                "exec",
                "-i",
                container_id,
                "python",
                "-c",
                script,
                str(container_port),
            ],
            input=json.dumps(event),
            capture_output=True,
            text=True,
            timeout=INVOCATION_TIMEOUT + 10,
            check=False,
        )
    except FileNotFoundError as exc:
        raise SystemExit(
            "Could not run docker exec to invoke the Lambda inside the verified "
            "container. Install Docker and start the Lambda container before "
            "running this smoke test.") from exc
    except subprocess.TimeoutExpired as exc:
        raise SystemExit(
            f"Timed out after {INVOCATION_TIMEOUT + 10} seconds invoking the "
            f"Lambda inside verified container {container_id!r}.") from exc

    if result.returncode == 2:
        details = result.stderr.strip() or "connection failed"
        raise SystemExit(
            "Could not connect to the Lambda function inside verified "
            f"container {container_id!r}: {details}")
    if result.returncode != 0:
        details = result.stderr.strip() or result.stdout.strip() or (
            f"docker exec exited with status {result.returncode}")
        raise SystemExit(
            "Could not invoke the Lambda inside verified container "
            f"{container_id!r}. Docker reported: {details}")

    try:
        payload = json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise SystemExit(
            "docker exec returned invalid Lambda invocation output for "
            f"container {container_id!r}: {exc}") from exc
    status_code = payload.get("status_code") if isinstance(payload, dict) else None
    text = payload.get("text") if isinstance(payload, dict) else None
    if not isinstance(status_code, int) or not isinstance(text, str):
        raise SystemExit(
            "docker exec did not return an HTTP status and body for container "
            f"{container_id!r}: {result.stdout[:200]!r}")
    return InvocationResponse(status_code, text)


def validate_lambda_response(response, expected_status):
    """Return (result, error) after checking the invocation HTTP and Lambda status."""
    if response.status_code != 200:
        return None, (
            f"Lambda invocation endpoint returned HTTP {response.status_code}: "
            f"{response.text}")
    try:
        result = response.json()
    except ValueError as exc:
        return None, f"Lambda invocation response was not valid JSON: {exc}"
    if not isinstance(result, dict):
        return None, f"Lambda invocation response was not a JSON object: {result!r}"

    actual_status = result.get("statusCode")
    if actual_status != expected_status:
        return None, (
            f"expected Lambda statusCode {expected_status}, got "
            f"{actual_status!r}; body={result.get('body')!r}")
    return result, None


def test_lambda_local():
    """Test the Lambda function running locally with RIE."""
    expected_bucket = require_test_bucket()
    container_id, container_port = verify_container_bucket(expected_bucket)

    # Test events
    test_events = []

    # Add test cases for each GDAL grid method
    grid_methods = ['min', 'max', 'idw', 'mean', 'count', 'stdev']
    for method in grid_methods:
        test_events.append({
            "name": f"Normal tile request - {method} method (Statue of Liberty)",
            "expected_status": 200,
            "event": {
                "pathParameters": {
                    "grid_method": method,
                    "zoom": "18",
                    "x": "77154",
                    "y": "98583.jpg"
                },
                "httpMethod": "GET",
                "path": f"/{method}/18/77154/98583.jpg",
                "headers": {
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
                }
            }
        })

    # Add no-data test case
    test_events.append({
        "name": "No data tile request (Null Island, outside US)",
        "expected_status": 302,
        "event": {
            "pathParameters": {
                "grid_method": "idw",
                "zoom": "18",
                "x": "0",
                "y": "0.jpg"
            },
            "httpMethod": "GET",
            "path": "/idw/18/0/0.jpg",
            "headers": {
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
            }
        }
    })

    failures = []

    for test_case in test_events:
        test_name = test_case["name"]
        test_event = test_case["event"]
        expected_status = test_case["expected_status"]

        print(f"\n{'='*60}")
        print(f"Testing: {test_name}")
        print(f"{'='*60}")
        print(f"Event: {json.dumps(test_event, indent=2)}")

        try:
            # Invoke inside the verified container so a host-port replacement
            # cannot redirect a request to a different container.
            response = invoke_lambda(container_id, container_port, test_event)
        except SystemExit as exc:
            print(f"❌ Error testing Lambda function: {exc}")
            if "Could not connect to the Lambda function" in str(exc):
                print("Make sure the Lambda container is running with:")
                print("docker run -d --name lidar-tile-generator-container "
                      '-v "$HOME/.aws-lambda-rie:/aws-lambda" -p 9000:8080 '
                      "--entrypoint /aws-lambda/aws-lambda-rie "
                      "-e AWS_ACCESS_KEY_ID -e AWS_SECRET_ACCESS_KEY "
                      "-e AWS_SESSION_TOKEN -e AWS_DEFAULT_REGION "
                      "-e CLOUDFRONT_DOMAIN -e S3_BUCKET_NAME "
                      "lidar-tile-generator conda run -n lidar python -m "
                      "awslambdaric lidar_tile_generator.lambda_handler")
                print("and S3_BUCKET_NAME is set to the same non-production test "
                      "bucket as the container.")
            failures.append((test_name, str(exc)))
            break

        result, error = validate_lambda_response(response, expected_status)
        if error:
            print(f"❌ {error}")
            failures.append((test_name, error))
            continue

        print("✅ Lambda function executed successfully!")
        print(f"Status Code: {result.get('statusCode')}")
        print(f"Headers: {result.get('headers', {})}")

        error = None
        if expected_status == 200:
            if not result.get("isBase64Encoded"):
                error = "expected a base64-encoded tile response"
            else:
                body = result.get("body")
                try:
                    if not isinstance(body, str) or not body:
                        raise ValueError("tile body is missing")
                    tile_data = base64.b64decode(body, validate=True)
                    if not tile_data:
                        raise ValueError("decoded tile body is empty")
                except (ValueError, binascii.Error) as exc:
                    error = f"invalid base64 tile response: {exc}"
                else:
                    # Save with method name in filename
                    grid_method = test_event['pathParameters']['grid_method']
                    filename = f'test_lambda_tile_{grid_method}.jpg'
                    try:
                        with open(filename, 'wb') as f:
                            f.write(tile_data)
                    except OSError as exc:
                        error = f"could not save {filename}: {exc}"
                    else:
                        print("✅ Response is base64 encoded (tile data)")
                        print(f"✅ Tile saved as {filename} ({len(tile_data)} bytes)")
        else:
            headers = result.get("headers", {})
            location = None
            if isinstance(headers, dict):
                for key, value in headers.items():
                    if str(key).lower() == "location":
                        location = value
                        break
            if not location:
                error = "expected a Location header for the no-data redirect"
            else:
                print("✅ Redirect response (no data tile)")
                print(f"Location: {location}")

        if error:
            print(f"❌ {error}")
            failures.append((test_name, error))

    print(f"\n{'='*60}")
    if failures:
        print(f"❌ {len(failures)} of {len(test_events)} Lambda smoke tests failed:")
        for test_name, reason in failures:
            print(f"  - {test_name}: {reason}")
        return False

    print(f"✅ All {len(test_events)} Lambda smoke tests passed")
    return True


def main():
    """Run the local Lambda smoke tests and return a process exit status."""
    return 0 if test_lambda_local() else 1


if __name__ == "__main__":
    sys.exit(main())
