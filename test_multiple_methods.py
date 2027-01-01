#!/usr/bin/env python3
"""
Test all grid methods directly without Docker
"""

import logging
import os
import tempfile

from lidar_tile_generator import generate_tile

# Set up logging
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


def test_all_methods():
    """Test all grid methods for the same tile in a clean cache namespace."""

    # Test parameters (Statue of Liberty area)
    zoom = 18
    x = 77154
    y = 98583

    # All supported grid methods
    grid_methods = ['min', 'max', 'idw', 'mean', 'count', 'stdev']

    # Tile and point-cloud caches are relative to the working directory. Run
    # from an empty directory so an earlier tile or point cloud cannot mask a
    # change to the conversion or rendering pipeline.
    output_dir = os.getcwd()
    with tempfile.TemporaryDirectory(prefix="lidar-direct-test-") as workdir:
        os.chdir(workdir)
        try:
            for method in grid_methods:
                print(f"\n{'='*50}")
                print(f"Testing method: {method}")
                print(f"{'='*50}")

                # Generate the tile
                tile_data, content_type, status_code = generate_tile(
                    method, zoom, x, y)

                if tile_data:
                    # Save the tile next to the caller, not in the temp cache.
                    filename = os.path.join(
                        output_dir, f"direct_test_tile_{method}.jpg")
                    with open(filename, 'wb') as f:
                        f.write(tile_data)
                    print(f"✅ Tile saved as {filename} "
                          f"({len(tile_data)} bytes)")
                    print(f"Content-Type: {content_type}")
                    print(f"Status Code: {status_code}")
                else:
                    print(f"❌ No tile data returned")
                    print(f"Content-Type: {content_type}")
                    print(f"Status Code: {status_code}")
        finally:
            os.chdir(output_dir)

if __name__ == "__main__":
    test_all_methods()
