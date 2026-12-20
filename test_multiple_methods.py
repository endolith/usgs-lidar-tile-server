#!/usr/bin/env python3
"""
Test all grid methods directly without Docker
"""

import logging
import sys

from lidar_tile_generator import generate_tile

# Set up logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

def test_all_methods():
    """Test all grid methods for the same tile"""

    # Test parameters (Statue of Liberty area)
    zoom = 18
    x = 77154
    y = 98583

    # All supported grid methods
    grid_methods = ['min', 'max', 'idw', 'mean', 'count', 'stdev']
    failures = []

    for method in grid_methods:
        print(f"\n{'='*50}")
        print(f"Testing method: {method}")
        print(f"{'='*50}")

        # Generate the tile
        try:
            tile_data, content_type, status_code = generate_tile(method, zoom, x, y)
        except Exception as exc:
            failures.append((method, f"{type(exc).__name__}: {exc}"))
            print(f"❌ Tile generation failed: {type(exc).__name__}: {exc}")
            continue

        if tile_data:
            # Save the tile
            filename = f"direct_test_tile_{method}.jpg"
            try:
                with open(filename, 'wb') as f:
                    f.write(tile_data)
            except OSError as exc:
                failures.append((method, f"save failed: {type(exc).__name__}: {exc}"))
                print(f"❌ Tile save failed: {type(exc).__name__}: {exc}")
                continue
            print(f"✅ Tile saved as {filename} ({len(tile_data)} bytes)")
            print(f"Content-Type: {content_type}")
            print(f"Status Code: {status_code}")
        else:
            failures.append((method, "no tile data returned"))
            print(f"❌ No tile data returned")
            print(f"Content-Type: {content_type}")
            print(f"Status Code: {status_code}")

    print(f"\n{'='*50}")
    if failures:
        print(f"❌ {len(failures)} of {len(grid_methods)} methods failed:")
        for method, reason in failures:
            print(f"  - {method}: {reason}")
        return False

    print(f"✅ All {len(grid_methods)} methods returned tile data")
    return True


def main():
    """Run the direct test and return a process exit status."""
    return 0 if test_all_methods() else 1


if __name__ == "__main__":
    sys.exit(main())
