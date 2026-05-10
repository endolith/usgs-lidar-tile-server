// CloudFront Function - replaces the Lambda authorizer.
// It checks if the zoom level in the request URL path is supported,
// and redirects base paths to the root.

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
        if (zoom !== 18 && zoom !== 19) {
            console.log('Unsupported zoom: ' + zoom);
            return {
                statusCode: 404,
                statusDescription: 'Not Found',
                headers: { 'content-type': { value: 'application/json' } },
                body: JSON.stringify({ message: 'Unsupported zoom level. Use 18 or 19.' })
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
    }

    return request;
}
