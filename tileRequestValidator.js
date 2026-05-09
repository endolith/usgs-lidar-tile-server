// CloudFront Function - replaces the Lambda authorizer.
// It checks if the zoom level in the request URL path is supported,
// and redirects base paths to the root.

function handler(event) {
    var request = event.request;
    var fullPath = request.uri;

    // ========== 1. Handle base paths redirect ==========
    // List of grid method base paths that should redirect to the root.
    // Matches the methods in your tile URL format: min, max, stdev, mean, idw, count.
    var basePaths = [
        '/min', '/min/',
        '/max', '/max/',
        '/stdev', '/stdev/',
        '/mean', '/mean/',
        '/idw', '/idw/',
        '/count', '/count/'
    ];

    for (var i = 0; i < basePaths.length; i++) {
        if (fullPath === basePaths[i]) {
            // Return a 302 redirect to the root.
            return {
                statusCode: 302,
                statusDescription: 'Found',
                headers: {
                    'location': { value: '/' }
                }
            };
        }
    }

    // ========== 2. Validate zoom level for tile requests ==========
    // Get the full path from the request.
    // Example: '/min/19/77033/97566.jpg'

    // Split the path into parts after stripping any leading/trailing slashes.
    // This results in a list like ['min', '19', '77033', '97566.jpg'].
    var trimmedPath = fullPath.replace(/^\/|\/$/g, '');  // strip leading/trailing slashes
    var pathParts = trimmedPath.split('/');

    // We expect the path to have at least two parts after stripping slashes (grid_method and zoom).
    // Full tile URLs have more segments (x, y.jpg); shorter paths get 404.
    if (pathParts.length < 2) {
        // Path is too short to contain a zoom level (e.g., '/min' already handled above).
        console.warn('Not found: Path is too short to contain a zoom level.');
        return {
            statusCode: 404,
            statusDescription: 'Not Found',
            headers: {
                'content-type': { value: 'application/json' }
            },
            body: JSON.stringify({ message: 'Invalid URL format. Expected /method/zoom/x/y.jpg' })
        };
    }

    // The zoom level is at index 1 in the list of path parts.
    // For '/min/19/...' -> pathParts[1] is '19'.
    var zoomLevelStr = pathParts[1];
    // Whole segment must be digits (Python int() rejects "19abc" / "19.5"; parseInt alone does not).
    if (!/^\d+$/.test(zoomLevelStr)) {
        console.error('Not found: zoom segment is not an integer.');
        return {
            statusCode: 404,
            statusDescription: 'Not Found',
            headers: {
                'content-type': { value: 'application/json' }
            },
            body: JSON.stringify({ message: 'Invalid zoom level. Must be an integer.' })
        };
    }
    var zoomLevel = parseInt(zoomLevelStr, 10);

    // Define the explicitly supported zoom levels.
    var supportedZoomLevels = [18, 19];

    // Check if the extracted zoom level is in the supported list.
    if (supportedZoomLevels.indexOf(zoomLevel) === -1) {
        console.warn('Not found: unsupported zoom level: ' + zoomLevel);
        return {
            statusCode: 404,
            statusDescription: 'Not Found',
            headers: {
                'content-type': { value: 'application/json' }
            },
            body: JSON.stringify({ message: 'Unsupported zoom level. Use 18 or 19.' })
        };
    } else {
        // If the zoom level is supported, allow the request to proceed.
        console.log('Allowed request for zoom level: ' + zoomLevel);
        return request;
    }
}
