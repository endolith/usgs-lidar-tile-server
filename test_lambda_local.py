#!/usr/bin/env python3
"""
Test script for local Lambda testing with Runtime Interface Emulator
"""

import json
import os

import requests

DEFAULT_S3_BUCKET = 'endolith-usgs-lidar-tiles'


def validate_test_bucket():
    """Refuse local runs that would write to the production tile bucket."""
    bucket = os.environ.get('S3_BUCKET_NAME')
    if not bucket or bucket == DEFAULT_S3_BUCKET:
        print("❌ S3_BUCKET_NAME must be set to a separate test bucket "
              f"(not {DEFAULT_S3_BUCKET!r}) before running local tests.")
        return False
    return True


def test_lambda_local():
    """Test the Lambda function running locally with RIE"""

    if not validate_test_bucket():
        return False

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
            print("docker run -d -v \"$HOME/.aws-lambda-rie:/aws-lambda\" -p 9000:8080 --entrypoint /aws-lambda/aws-lambda-rie -e AWS_ACCESS_KEY_ID -e AWS_SECRET_ACCESS_KEY -e AWS_SESSION_TOKEN -e AWS_DEFAULT_REGION -e CLOUDFRONT_DOMAIN -e S3_BUCKET_NAME lidar-tile-generator conda run -n lidar python -m awslambdaric lidar_tile_generator.lambda_handler")
        except Exception as e:
            print(f"❌ Error testing Lambda function: {e}")

    return True


if __name__ == "__main__":
    if not test_lambda_local():
        raise SystemExit(1)
