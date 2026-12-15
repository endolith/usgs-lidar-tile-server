// CloudFront Function - replaces the Lambda authorizer.
// It checks if the zoom level in the request URL path is supported,
// and redirects base paths to the root.

// 3DEP geographic coverage as crude lon/lat bounding boxes:
// [lon_min, lon_max, lat_min, lat_max].  Derived from resources.geojson
// (see extract_geojson_bounds.py).  Bounding-box intersection over-includes
// some ocean tiles near the coasts, but never falsely rejects a tile that
// touches real coverage, which is what we care about.
var COVERAGE_REGIONS = [
    [-166.85, -64.56, -0.01, 71.39],   // Main US coverage (CONUS, Alaska, Hawaii, PR/VI)
    [144.60, 146.08, 13.22, 18.18]     // Pacific territories (Guam, CNMI)
];
