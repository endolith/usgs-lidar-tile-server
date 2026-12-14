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

// Returns [lon_min, lon_max, lat_min, lat_max] of a Web-Mercator XYZ tile.
// Math.sinh is part of the CloudFront Functions JS 2.0 runtime (see
// https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/functions-javascript-runtime-20.html).
function tileLonLatBounds(x, y, z) {
    var n = Math.pow(2, z);
    var lonMin = x / n * 360.0 - 180.0;
    var lonMax = (x + 1) / n * 360.0 - 180.0;
    var latMinRad = Math.atan(Math.sinh(Math.PI * (1 - 2 * (y + 1) / n)));
    var latMaxRad = Math.atan(Math.sinh(Math.PI * (1 - 2 * y / n)));
    return [lonMin, lonMax, latMinRad * 180 / Math.PI, latMaxRad * 180 / Math.PI];
}

// True if the tile's lon/lat bounding box overlaps any 3DEP region.
function tileIntersects3DEP(x, y, z) {
    var b = tileLonLatBounds(x, y, z);
    for (var i = 0; i < COVERAGE_REGIONS.length; i++) {
        var r = COVERAGE_REGIONS[i];
        if (!(b[1] <= r[0] || r[1] <= b[0] || b[3] <= r[2] || r[3] <= b[2])) {
            return true;
        }
    }
    return false;
}

function handler(event) {
    var request = event.request;
    var uri = request.uri;

    // 1. Redirect base paths (with or without trailing slash)
    var basePaths = [
        '/min', '/min/', '/max', '/max/',
        '/stdev', '/stdev/', '/mean', '/mean/',
        '/idw', '/idw/', '/count', '/count/'
    ];
    if (basePaths.indexOf(uri) !== -1) {
        return {
            statusCode: 302,
            statusDescription: 'Found',
            headers: { 'location': { value: '/' } }
        };
    }

    // 2. Split path into segments
    var parts = uri.split('/');
    // Expect at least method + zoom (3 segments)
    if (parts.length >= 3) {
        var method = parts[1];
        var zoomSegment = parts[2];

        // Validate grid method
        var validMethods = ['min', 'max', 'stdev', 'mean', 'idw', 'count'];
        if (validMethods.indexOf(method) === -1) {
            console.log('Invalid method: ' + method);
            return {
                statusCode: 404,
                statusDescription: 'Not Found',
                headers: { 'content-type': { value: 'application/json' } },
                body: JSON.stringify({ message: 'Invalid grid method. Allowed: min, max, stdev, mean, idw, count.' })
            };
        }

        // Validate zoom segment is all digits (positive integer) - no letters, no decimal point
        if (!/^\d+$/.test(zoomSegment)) {
            console.log('Zoom not integer: ' + zoomSegment);
            return {
                statusCode: 404,
                statusDescription: 'Not Found',
                headers: { 'content-type': { value: 'application/json' } },
                body: JSON.stringify({ message: 'Zoom level must be an integer.' })
            };
        }

        var zoom = parseInt(zoomSegment, 10);
        // Mirrors MIN_TILE_ZOOM..MAX_TILE_ZOOM in lidar_tile_generator.py.
        // The generator also returns 404 above a tile's density-limited max
        // zoom, which this validator cannot compute.
        if (zoom < 14 || zoom > 19) {
            console.log('Unsupported zoom: ' + zoom);
            return {
                statusCode: 404,
                statusDescription: 'Not Found',
                headers: { 'content-type': { value: 'application/json' } },
                body: JSON.stringify({ message: 'Unsupported zoom level. Use 14-19.' })
            };
        }

        // Ensure we have at least x and y parts (5 segments total)
        if (parts.length < 5) {
            console.log('Incomplete path: ' + uri);
            return {
                statusCode: 404,
                statusDescription: 'Not Found',
                headers: { 'content-type': { value: 'application/json' } },
                body: JSON.stringify({ message: 'Invalid URL. Expected /method/zoom/x/y.jpg' })
            };
        }

        // Check for .jpg extension in last segment
        var lastSegment = parts[parts.length - 1];
        if (lastSegment.indexOf('.jpg') === -1) {
            return {
                statusCode: 404,
                statusDescription: 'Not Found',
                headers: { 'content-type': { value: 'application/json' } },
                body: JSON.stringify({ message: 'Invalid URL. Elevation tiles must have a .jpg extension.' })
            };
        }

        // Parse x/y and validate they are non-negative integers
        var xStr = parts[3];
        var yStr = parts[4].split('.')[0];
        if (!/^\d+$/.test(xStr) || !/^\d+$/.test(yStr)) {
            console.log('Non-integer tile coordinates: ' + xStr + '/' + yStr);
            return {
                statusCode: 404,
                statusDescription: 'Not Found',
                headers: { 'content-type': { value: 'application/json' } },
                body: JSON.stringify({ message: 'Tile coordinates must be non-negative integers.' })
            };
        }
        var x = parseInt(xStr, 10);
        var y = parseInt(yStr, 10);

        // Geofence: tiles outside 3DEP coverage get the static no_data tile so
        // map viewers (e.g. iD Editor) stop trying neighbouring zooms, without
        // ever waking up the origin Lambda.  See README "No-Data Handling".
        if (!tileIntersects3DEP(x, y, zoom)) {
            console.log('Outside 3DEP coverage: ' + method + '/' + zoom + '/' + x + '/' + y);
            return {
                statusCode: 302,
                statusDescription: 'Found',
                headers: { 'location': { value: '/no_data.jpg' } }
            };
        }
    }

    return request;
}
