#!/usr/bin/env python3
"""
Script to verify the tile bounds and test coordinates
"""

# The bounds from our calculation
THREEDEP_TILE_BOUNDS = {
    18: (9572, 237445, 131066, 206546),
    19: (19144, 474891, 262133, 413093),
}

def check_tile(zoom, x, y, description):
    """Check if a tile is within bounds."""
    if zoom not in THREEDEP_TILE_BOUNDS:
        print(f"❌ {description}: Zoom {zoom} not supported")
        return False

    min_x, max_x, min_y, max_y = THREEDEP_TILE_BOUNDS[zoom]

    print(f"\n{description}:")
    print(f"  Zoom: {zoom}, X: {x}, Y: {y}")
    print(f"  Bounds: X({min_x} to {max_x}), Y({min_y} to {max_y})")

    x_ok = min_x <= x <= max_x
    y_ok = min_y <= y <= max_y

    print(f"  X check: {x} {'✅' if x_ok else '❌'} ({'in' if x_ok else 'out of'} range)")
    print(f"  Y check: {y} {'✅' if y_ok else '❌'} ({'in' if y_ok else 'out of'} range)")

    if x_ok and y_ok:
        print(f"  Result: ✅ ALLOWED")
        return True
    else:
        print(f"  Result: ❌ DENIED")
        return False

def main():
    print("Verifying Tile Bounds")
    print("=" * 50)

    # Test the "inside" tiles that should be allowed (with corrected coordinates)
    print("\nTesting 'Inside' tiles (should be ALLOWED):")
    check_tile(18, 77154, 150000, "Zoom18InsideAllow (corrected)")
    check_tile(19, 154308, 300000, "Zoom19InsideAllow (corrected)")

    # Test some boundary edge cases
    print("\nTesting boundary edge cases:")
    zoom18_min_x, zoom18_max_x, zoom18_min_y, zoom18_max_y = THREEDEP_TILE_BOUNDS[18]
    check_tile(18, zoom18_min_x, zoom18_min_y, "Zoom18 Southwest corner")
    check_tile(18, zoom18_max_x, zoom18_max_y, "Zoom18 Northeast corner")

    zoom19_min_x, zoom19_max_x, zoom19_min_y, zoom19_max_y = THREEDEP_TILE_BOUNDS[19]
    check_tile(19, zoom19_min_x, zoom19_min_y, "Zoom19 Southwest corner")
    check_tile(19, zoom19_max_x, zoom19_max_y, "Zoom19 Northeast corner")

    # Test some clearly outside tiles
    print("\nTesting 'Outside' tiles (should be DENIED):")
    check_tile(18, 0, 0, "Zoom18 Ocean (0,0)")
    check_tile(18, 9000, 150000, "Zoom18 West")
    check_tile(18, 240000, 150000, "Zoom18 East")
    check_tile(18, 120000, 210000, "Zoom18 North")
    check_tile(18, 120000, 130000, "Zoom18 South")

if __name__ == "__main__":
    main()
