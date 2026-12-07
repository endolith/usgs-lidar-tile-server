#!/usr/bin/env python3
"""
Test all grid methods directly without Docker
"""

import logging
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

    for method in grid_methods:
        print(f"\n{'='*50}")
        print(f"Testing method: {method}")
        print(f"{'='*50}")

        # Generate the tile
        tile_data, content_type, status_code = generate_tile(method, zoom, x, y)

        if tile_data:
            # Save the tile
            filename = f"direct_test_tile_{method}.jpg"
            with open(filename, 'wb') as f:
                f.write(tile_data)
            print(f"✅ Tile saved as {filename} ({len(tile_data)} bytes)")
            print(f"Content-Type: {content_type}")
            print(f"Status Code: {status_code}")
        else:
            print(f"❌ No tile data returned")
            print(f"Content-Type: {content_type}")
            print(f"Status Code: {status_code}")

if __name__ == "__main__":
    test_all_methods()
