#!/usr/bin/env python3
"""
Test script for the enhanced zoom level authorizer with boundary checking.
"""

import json
import sys
import os

# Add the current directory to the Python path so we can import the authorizer
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from zoom_level_authorizer import lambda_handler


def test_authorizer(test_file):
    """Test the authorizer with a given test event file."""
    print(f"\n{'='*60}")
    print(f"Testing: {test_file}")
    print(f"{'='*60}")

    # Load test event
    with open(test_file, 'r') as f:
        event = json.load(f)

    print(f"Event: {json.dumps(event, indent=2)}")

    # Call the authorizer
    try:
        result = lambda_handler(event, None)
        print(f"\nResult: {json.dumps(result, indent=2)}")

        # Check if it was allowed or denied
        effect = result['policyDocument']['Statement'][0]['Effect']
        if effect == 'Allow':
            print("✅ Request ALLOWED")
        else:
            print("❌ Request DENIED")

    except Exception as e:
        print(f"❌ Error: {e}")
        import traceback
        traceback.print_exc()


def main():
    """Run all authorizer tests."""
    print("Testing Enhanced Zoom Level Authorizer with Boundary Checking")
    print("=" * 60)

    # Test files organized by category
    test_files = [
        # Zoom level validation tests
        "test_events/Zoom17Deny authorizer_test.json",
        "test_events/Zoom0Deny authorizer_test.json",
        "test_events/Zoom20Deny authorizer_test.json",

        # Zoom 18 tests
        "test_events/Zoom18InsideAllow authorizer_test.json",
        "test_events/Zoom18OceanDeny authorizer_test.json",
        "test_events/Zoom18WestDeny authorizer_test.json",
        "test_events/Zoom18EastDeny authorizer_test.json",
        "test_events/Zoom18NorthDeny authorizer_test.json",
        "test_events/Zoom18SouthDeny authorizer_test.json",

        # Zoom 19 tests
        "test_events/Zoom19InsideAllow authorizer_test.json",
        "test_events/Zoom19WestDeny authorizer_test.json",
        "test_events/Zoom19EastDeny authorizer_test.json",
        "test_events/Zoom19NorthDeny authorizer_test.json",
        "test_events/Zoom19SouthDeny authorizer_test.json",
    ]

    passed = 0
    failed = 0

    for test_file in test_files:
        if os.path.exists(test_file):
            test_authorizer(test_file)
            # Count results (this is a simple check - in a real test we'd validate expected vs actual)
            passed += 1
        else:
            print(f"\n⚠️  Test file not found: {test_file}")
            failed += 1

    print(f"\n{'='*60}")
    print("Testing complete!")
    print(f"Tests run: {passed + failed}")
    print(f"Files found: {passed}")
    print(f"Files missing: {failed}")
    print(f"{'='*60}")


if __name__ == "__main__":
    main()
