import json
import logging
import sys
import math

# Configure logging for Lambda
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s.%(msecs)03d %(message)s',
    datefmt='%H:%M:%S',
    stream=sys.stderr,
    force=True  # Force logging reconfiguration to ensure our settings take effect
)
logger = logging.getLogger(__name__)

# 3DEP geographic coverage regions (from resources.geojson analysis)
# Format: (lon_min, lon_max, lat_min, lat_max)
_3DEP_REGIONS = [
    (-166.85, -64.56, -0.01, 71.39),    # Main US coverage (Alaska, Hawaii, CONUS, PR/VI)
    (144.60, 146.08, 13.22, 18.18),     # Pacific territories (Guam, CNMI)
]

def _tile_bounds_lonlat(x: int, y: int, z: int) -> tuple[float, float, float, float]:
    """
    Returns (lon_min, lon_max, lat_min, lat_max) of a Web-Mercator tile.
    """
    n = 2 ** z
    lon_min = x / n * 360.0 - 180.0
    lon_max = (x + 1) / n * 360.0 - 180.0
    lat_min_rad = math.atan(math.sinh(math.pi * (1 - 2 * (y + 1) / n)))
    lat_max_rad = math.atan(math.sinh(math.pi * (1 - 2 * y / n)))
    lat_min, lat_max = math.degrees(lat_min_rad), math.degrees(lat_max_rad)
    return lon_min, lon_max, lat_min, lat_max

def _intersects(r1, r2) -> bool:
    """Axis-aligned rectangle intersection in lon/lat."""
    lon1_min, lon1_max, lat1_min, lat1_max = r1
    lon2_min, lon2_max, lat2_min, lat2_max = r2
    return not (lon1_max <= lon2_min or lon2_max <= lon1_min or
                lat1_max <= lat2_min or lat2_max <= lat1_min)

def _tile_in_3dep(x: int, y: int, z: int) -> bool:
    """Return True if ANY part of the Web-Mercator tile overlaps a 3DEP region.

    We use simple axis-aligned bounding-box intersection in lon/lat.  This
    guarantees no rejection of genuinely overlapping tiles.  It may
    occasionally over-include (especially at very low zooms) which is
    acceptable and far cheaper than full geometry tests.
    """

    tile_rect = _tile_bounds_lonlat(x, y, z)  # (lon_min, lon_max, lat_min, lat_max)
    return any(_intersects(tile_rect, region) for region in _3DEP_REGIONS)


def lambda_handler(event, context):
    """
    A Lambda function that acts as a REQUEST-type API Gateway authorizer.
    It checks if the zoom level in the request URL path is supported and if the tile
    is within the USGS 3DEP coverage area.
    """
    try:
        # Get the full path from the event.
        # Example: '/min/19/77033/97566.jpg'
        full_path = event.get('path', '')

        # Split the path into parts after stripping any leading/trailing slashes.
        # This results in a list like ['min', '19', '77033', '97566.jpg'].
        path_parts = full_path.strip('/').split('/')

        # We expect the path to have at least 4 parts: method, zoom, x, y
        if len(path_parts) < 4:
            logger.warning("Denied: Path is too short to contain all required parameters.")
            return {
                'principalId': 'user',
                'policyDocument': {
                    'Version': '2012-10-17',
                    'Statement': [{
                        'Action': 'execute-api:Invoke',
                        'Effect': 'Deny',
                        'Resource': event['methodArn']
                    }]
                }
            }

        # Extract parameters
        grid_method = path_parts[0]  # 'min', 'max', 'idw', etc.
        zoom_level_str = path_parts[1]
        x_str = path_parts[2]
        y_str = path_parts[3].split('.')[0]  # Remove .jpg extension

        # Validate zoom level
        zoom_level = int(zoom_level_str)

        # Define the explicitly supported zoom levels.
        supported_zoom_levels = range(21)

        # Check if the extracted zoom level is in the supported list.
        if zoom_level not in supported_zoom_levels:
            logger.warning(f"Rejected request for unsupported zoom level: {zoom_level}")
            return {
                'principalId': 'user',
                'policyDocument': {
                    'Version': '2012-10-17',
                    'Statement': [{
                        'Action': 'execute-api:Invoke',
                        'Effect': 'Deny',
                        'Resource': event['methodArn']
                    }]
                }
            }

        # Validate tile coordinates
        try:
            x = int(x_str)
            y = int(y_str)
        except ValueError:
            logger.warning(f"Invalid tile coordinates: x={x_str}, y={y_str}")
            return {
                'principalId': 'user',
                'policyDocument': {
                    'Version': '2012-10-17',
                    'Statement': [{
                        'Action': 'execute-api:Invoke',
                        'Effect': 'Deny',
                        'Resource': event['methodArn']
                    }]
                }
            }

        # Check if tile is within valid range for the zoom level
        max_tile = 2 ** zoom_level - 1
        if x < 0 or x > max_tile or y < 0 or y > max_tile:
            logger.warning(f"Tile coordinates out of range for zoom {zoom_level}: x={x}, y={y}")
            return {
                'principalId': 'user',
                'policyDocument': {
                    'Version': '2012-10-17',
                    'Statement': [{
                        'Action': 'execute-api:Invoke',
                        'Effect': 'Deny',
                        'Resource': event['methodArn']
                    }]
                }
            }

        # Check if tile is within 3DEP coverage area using geographic intersection
        if not _tile_in_3dep(x, y, zoom_level):
            logger.info(f"Rejected tile outside 3DEP coverage: {grid_method}/{zoom_level}/{x}/{y}")
            return {
                'principalId': 'user',
                'policyDocument': {
                    'Version': '2012-10-17',
                    'Statement': [{
                        'Action': 'execute-api:Invoke',
                        'Effect': 'Deny',
                        'Resource': event['methodArn']
                    }]
                }
            }

        # If we get here, the request is valid
        logger.info(f"Allowed request for tile: {grid_method}/{zoom_level}/{x}/{y}")
        return {
            'principalId': 'user',
            'policyDocument': {
                'Version': '2012-10-17',
                'Statement': [{
                    'Action': 'execute-api:Invoke',
                    'Effect': 'Allow',
                    'Resource': event['methodArn']
                }]
            }
        }

    except (ValueError, IndexError) as e:
        # Catch errors from invalid URL formats (e.g., non-integer zoom).
        logger.error(f"Denied request due to invalid data format: {e}")
        return {
            'principalId': 'user',
            'policyDocument': {
                'Version': '2012-10-17',
                'Statement': [{
                    'Action': 'execute-api:Invoke',
                    'Effect': 'Deny',
                    'Resource': event['methodArn']
                }]
            }
        }
