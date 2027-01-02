#!/usr/bin/env python3
"""
Test script for local Lambda testing with Runtime Interface Emulator
"""

import json
import os
import subprocess

import requests

PRODUCTION_BUCKET = "endolith-usgs-lidar-tiles"
ENDPOINT_PORT = 9000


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


def verify_running_container(expected_bucket):
    """Require the container publishing the smoke-test port to match our setup."""
    result = _run_docker(
        [
            "ps",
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
            "Start one with test_lambda.bat, docker compose up -d lambda, or "
            "the documented docker run command before running this smoke test.")
    if len(container_ids) > 1:
        raise SystemExit(
            f"Multiple Docker containers publish port {ENDPOINT_PORT}: "
            f"{', '.join(container_ids)}. Stop extras so the smoke test can "
            "verify the container receiving its requests.")
    container_id = container_ids[0]

    inspect = _run_docker(
        ["inspect", "--format", "{{json .Config.Env}}", container_id],
        f"inspect container {container_id!r}",
    )
    try:
        env_entries = json.loads(inspect.stdout)
    except json.JSONDecodeError as exc:
        raise SystemExit(
            "docker inspect returned invalid environment JSON for container "
            f"{container_id!r}: {exc}") from exc
    if not isinstance(env_entries, list):
        raise SystemExit(
            "docker inspect did not return an environment list for container "
            f"{container_id!r}.")

    container_env = {}
    for entry in env_entries:
        if isinstance(entry, str) and "=" in entry:
            key, value = entry.split("=", 1)
            container_env[key] = value

    container_bucket = container_env.get("S3_BUCKET_NAME")
    if container_bucket is None:
        raise SystemExit(
            f"Container {container_id!r} does not set S3_BUCKET_NAME, so this "
            f"smoke test cannot confirm it uses {expected_bucket!r}. Restart "
            "the container with the same S3_BUCKET_NAME as this shell.")
    container_bucket = container_bucket.strip()
    if container_bucket.lower() == PRODUCTION_BUCKET:
        raise SystemExit(
            f"Container {container_id!r} uses the production bucket "
            f"{PRODUCTION_BUCKET!r}. Restart it with the same non-production "
            "S3_BUCKET_NAME as this shell before running smoke tests.")
    if container_bucket != expected_bucket:
        raise SystemExit(
            f"Container {container_id!r} uses "
            f"S3_BUCKET_NAME={container_bucket!r}, but this smoke test is "
            f"configured for {expected_bucket!r}. Restart the container with "
            "the same S3_BUCKET_NAME as this shell.")
    if not container_env.get("CLOUDFRONT_DOMAIN", "").strip():
        raise SystemExit(
            f"Container {container_id!r} does not set CLOUDFRONT_DOMAIN. "
            "Restart it with a CloudFront domain so the no-data smoke test "
            "receives a redirect instead of a server error.")
    return container_id


def test_lambda_local():
    """Test the Lambda function running locally with RIE"""
    expected_bucket = require_test_bucket()
    verify_running_container(expected_bucket)

    # Test events
    test_events = []

    # Add test cases for each GDAL grid method
    grid_methods = ['min', 'max', 'idw', 'mean', 'count', 'stdev']
    for method in grid_methods:
        test_events.append({
            "name": f"Normal tile request - {method} method (Statue of Liberty)",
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

    for test_case in test_events:
        test_name = test_case["name"]
        test_event = test_case["event"]

        print(f"\n{'='*60}")
        print(f"Testing: {test_name}")
        print(f"{'='*60}")
        print(f"Event: {json.dumps(test_event, indent=2)}")

        try:
            # Send request to local Lambda endpoint
            response = requests.post(
                "http://localhost:9000/2015-03-31/functions/function/invocations",
                json=test_event,
                timeout=300  # 5 minute timeout for tile generation
            )

            if response.status_code == 200:
                result = response.json()
                print(f"✅ Lambda function executed successfully!")
                print(f"Status Code: {result.get('statusCode')}")
                print(f"Headers: {result.get('headers', {})}")

                if result.get('isBase64Encoded'):
                    print(f"✅ Response is base64 encoded (tile data)")
                    # Decode and save the tile
                    import base64
                    tile_data = base64.b64decode(result['body'])
                    # Save with method name in filename
                    grid_method = test_event['pathParameters']['grid_method']
                    filename = f'test_lambda_tile_{grid_method}.jpg'
                    with open(filename, 'wb') as f:
                        f.write(tile_data)
                    print(f"✅ Tile saved as {filename} ({len(tile_data)} bytes)")
                elif result.get('statusCode') == 302:
                    print(f"✅ Redirect response (no data tile)")
                    print("Location: "
                          f"{result.get('headers', {}).get('Location')}")
                else:
                    print(f"Response body: {result.get('body')}")
            else:
                print("❌ Lambda function failed with status "
                      f"{response.status_code}")
                print(f"Response: {response.text}")

        except requests.exceptions.ConnectionError:
            print("❌ Could not connect to Lambda function")
            print("Make sure the Lambda container is running with:")
            print("docker run -d -v \"$env:USERPROFILE\\.aws-lambda-rie:/aws-lambda\" -v \"$env:USERPROFILE\\.aws:/root/.aws\" -p 9000:8080 --entrypoint /aws-lambda/aws-lambda-rie -e S3_BUCKET_NAME=$env:S3_BUCKET_NAME -e AWS_ACCESS_KEY_ID -e AWS_SECRET_ACCESS_KEY lidar-tile-generator conda run -n lidar python -m awslambdaric lidar_tile_generator.lambda_handler")
            print("and S3_BUCKET_NAME is set to a non-production test bucket.")
        except Exception as e:
            print(f"❌ Error testing Lambda function: {e}")


if __name__ == "__main__":
    test_lambda_local()
