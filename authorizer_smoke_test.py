#!/usr/bin/env python3
"""Simple programmatic smoke-test for zoom_level_authorizer.
   It generates a handful of tiles (inside & outside the 3DEP coverage)
   at several zoom levels, feeds them to lambda_handler and prints a
   PASSED / FAILED summary.
   – Uses only Python std-lib (no mercantile dependency).
"""
import json, math, sys, pathlib
from zoom_level_authorizer import lambda_handler
from zoom_level_authorizer import _tile_in_3dep

# --- helpers ---------------------------------------------------------------

def lonlat_to_tile(lon: float, lat: float, z: int) -> tuple[int, int]:
    """Return (x,y) slippy-map tile containing lon/lat at zoom z."""
    n = 1 << z
    x = int((lon + 180.0) / 360.0 * n)
    y = int((1.0 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2.0 * n)
    return x, y


def make_event(grid_method: str, z: int, x: int, y: int) -> dict:
    """Minimal API-Gateway event for the authorizer."""
    path = f"/{grid_method}/{z}/{x}/{y}.jpg"
    return {
        "type": "REQUEST",
        "methodArn": f"arn:aws:execute-api:dummy/prod/GET{path}",
        "path": path,
        "pathParameters": {
            "grid_method": grid_method,
            "zoom": str(z),
            "x": str(x),
            "y": f"{y}.jpg",
        },
    }

# --- test points -----------------------------------------------------------
INSIDE_W   = (-150.0,  60.0)   # Alaska
INSIDE_E   = ( 145.0,  16.0)   # Guam
OUT_ATL    = (- 30.0,  30.0)   # mid-Atlantic
OUT_EUROPE = (  10.0,  50.0)   # Europe
OUT_ASIA   = ( 110.0,  40.0)   # Asia mainland
OUT_SOUTH  = (- 80.0, -30.0)   # South Atlantic, below dataset latitude

points = [
    (INSIDE_W,   True,  "Inside western band"),
    (INSIDE_E,   True,  "Inside eastern band"),
    (OUT_ATL,   False,  "Atlantic outside"),
    (OUT_EUROPE,False,  "Europe outside"),
    (OUT_ASIA,  False,  "Asia outside"),
    (OUT_SOUTH, False,  "Below latitude range"),
]

zoom_levels = [3, 5, 10, 18, 19]

passed = 0
failed = 0
for (lon, lat), inside_flag, label in points:
    for z in zoom_levels:
        x, y = lonlat_to_tile(lon, lat, z)
        ev  = make_event("min", z, x, y)
        result = lambda_handler(ev, None)
        eff   = result["policyDocument"]["Statement"][0]["Effect"]
        allowed = eff == "Allow"
        expect_allow = _tile_in_3dep(x, y, z)
        outcome = "PASS" if allowed == expect_allow else "FAIL"
        print(f"z={z:02d} tile=({x},{y}) {label:24s} -> {eff:5s}  {outcome}")
        if outcome == "PASS":
            passed += 1
        else:
            failed += 1

print("\nSummary:")
print(f"  Passed: {passed}")
print(f"  Failed: {failed}")
if failed:
    sys.exit(1)
