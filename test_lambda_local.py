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
    params = event["pathParameters"]
    method = params["grid_method"]
    zoom = params["zoom"]
    x = params["x"]
    y = params["y"].rsplit(".", 1)[0]
    key = f"{method}/{zoom}/{x}/{y}.jpg"
    stored = boto3.client("s3").get_object(
        Bucket=bucket_name, Key=key)["Body"].read()
    return key, stored


def test_lambda_local():
    """Test the Lambda function running locally with RIE"""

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

    failures = []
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
                    # Decode and save the tile for visual inspection.
                    tile_data = base64.b64decode(result['body'])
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
            print("docker run -d -v \"$env:USERPROFILE\\.aws-lambda-rie:/aws-lambda\" -v \"$env:USERPROFILE\\.aws:/root/.aws\" -p 9000:8080 --entrypoint /aws-lambda/aws-lambda-rie lidar-tile-generator conda run -n lidar python -m awslambdaric lidar_tile_generator.lambda_handler")
        except Exception as e:
            failures.append(test_name)
            print(f"❌ Error testing Lambda function: {e}")

    if failures:
        raise SystemExit(
            f"{len(failures)} smoke test case(s) failed: {', '.join(failures)}")


if __name__ == "__main__":
    test_lambda_local()
