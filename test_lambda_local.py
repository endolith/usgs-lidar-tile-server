#!/usr/bin/env python3
"""
Test script for local Lambda testing with Runtime Interface Emulator
"""

import base64
import json
import os

import boto3
import requests


BUCKET_NAME = os.environ.get('S3_BUCKET_NAME')


def expected_tile_key(event):
    """Return the S3 key this event should generate."""
    params = event["pathParameters"]
    return (
        f"{params['grid_method']}/{params['zoom']}/{params['x']}/"
        f"{params['y'].rsplit('.', 1)[0]}.jpg"
    )


def verify_published_tile(result, event, bucket_name):
    """Require a cacheable response and a matching newly written S3 object."""
    if not bucket_name:
        raise RuntimeError(
            "S3_BUCKET_NAME must be set in the host shell to the same test "
            "bucket used by the Lambda container")
    headers = {
        key.lower(): value for key, value in (result.get("headers") or {}).items()
    }
    cache_control = headers.get("cache-control", "")
    if "no-store" in cache_control.lower():
        raise RuntimeError(
            "Tile rendered but publication was withheld "
            f"(Cache-Control: {cache_control})")
    key = expected_tile_key(event)
    stored = boto3.client("s3").get_object(
        Bucket=bucket_name, Key=key)["Body"].read()
    return key, stored


def test_lambda_local():
    """Test the Lambda function running locally with RIE"""
    if not BUCKET_NAME:
        raise SystemExit(
            "S3_BUCKET_NAME must be set in the host shell to the same test "
            "bucket used by the Lambda container")

    # Test events
    test_events = []

    # Add test cases for each GDAL grid method
    grid_methods = ['min', 'max', 'idw', 'mean', 'count', 'stdev']
    for method in grid_methods:
        test_events.append({
            "name": f"Normal tile request - {method} method (Statue of Liberty)",
            "expected": "jpeg",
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
        "expected": "redirect",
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
    s3_client = boto3.client("s3")
    for test_case in test_events:
        test_name = test_case["name"]
        test_event = test_case["event"]

        print(f"\n{'='*60}")
        print(f"Testing: {test_name}")
        print(f"{'='*60}")
        print(f"Event: {json.dumps(test_event, indent=2)}")

        try:
            if test_case["expected"] == "jpeg":
                key = expected_tile_key(test_event)
                s3_client.delete_object(Bucket=BUCKET_NAME, Key=key)
                print(f"Deleted prior test object s3://{BUCKET_NAME}/{key}")

            # Send request to local Lambda endpoint
            response = requests.post(
                "http://localhost:9000/2015-03-31/functions/function/invocations",
                json=test_event,
                timeout=300  # 5 minute timeout for tile generation
            )

            if response.status_code != 200:
                raise RuntimeError(
                    "RIE endpoint failed with status "
                    f"{response.status_code}: {response.text}")
            result = response.json()
            status = result.get("statusCode")
            headers = {
                key.lower(): value
                for key, value in (result.get("headers") or {}).items()
            }
            print("✅ Lambda function executed successfully!")
            print(f"Status Code: {status}")
            print(f"Headers: {result.get('headers', {})}")

            expected = test_case["expected"]
            if expected == "jpeg":
                if status != 200:
                    raise RuntimeError(
                        f"Expected HTTP 200 JPEG, got {status}: "
                        f"{str(result.get('body'))[:200]}")
                if not result.get('isBase64Encoded'):
                    raise RuntimeError(
                        "Expected base64-encoded JPEG, got a non-tile response")
                print("✅ Response is base64 encoded (tile data)")
                # Decode and save the tile for visual inspection.
                tile_data = base64.b64decode(result['body'], validate=True)
                grid_method = test_event['pathParameters']['grid_method']
                filename = f'test_lambda_tile_{grid_method}.jpg'
                with open(filename, 'wb') as f:
                    f.write(tile_data)
                key, stored = verify_published_tile(
                    result, test_event, BUCKET_NAME)
                if stored != tile_data:
                    raise RuntimeError(
                        f"S3 object {key} does not match rendered JPEG")
                print(f"✅ Tile saved as {filename} ({len(tile_data)} bytes)")
                print(f"✅ Verified published S3 object s3://{BUCKET_NAME}/{key}")
            elif expected == "redirect":
                if status != 302:
                    raise RuntimeError(
                        f"Expected HTTP 302 no-data redirect, got {status}: "
                        f"{str(result.get('body'))[:200]}")
                location = headers.get("location", "")
                if not location.endswith("/no_data.jpg"):
                    raise RuntimeError(
                        f"Redirect location is not no_data.jpg: {location!r}")
                print("✅ Redirect response (no data tile)")
                print(f"Location: {location}")
            else:
                raise RuntimeError(f"Unknown expected result: {expected!r}")

        except requests.exceptions.ConnectionError:
            failures.append(test_name)
            print("❌ Could not connect to Lambda function")
            print("If you used test_lambda.bat, rerun it after fixing the connection.")
            print("For a manually built untagged image, make sure the container is running with:")
            print("docker run -d -v \"$env:USERPROFILE\\.aws-lambda-rie:/aws-lambda\" -p 9000:8080 --entrypoint /aws-lambda/aws-lambda-rie -e AWS_ACCESS_KEY_ID -e AWS_SECRET_ACCESS_KEY -e AWS_SESSION_TOKEN -e AWS_DEFAULT_REGION=us-east-2 -e CLOUDFRONT_DOMAIN=your-cloudfront-domain.cloudfront.net -e AWS_LAMBDA_FUNCTION_NAME=test -e S3_BUCKET_NAME=your-test-bucket lidar-tile-generator conda run -n lidar python -m awslambdaric lidar_tile_generator.lambda_handler")
        except Exception as e:
            failures.append(test_name)
            print(f"❌ Error testing Lambda function: {e}")

    if failures:
        raise SystemExit(
            f"{len(failures)} smoke test case(s) failed: {', '.join(failures)}")


if __name__ == "__main__":
    test_lambda_local()
