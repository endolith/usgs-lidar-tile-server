import json
import logging
import sys

# Configure logging for Lambda
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s.%(msecs)03d %(message)s',
    datefmt='%H:%M:%S',
    stream=sys.stderr,
    force=True  # Force logging reconfiguration to ensure our settings take effect
)
logger = logging.getLogger(__name__)


def lambda_handler(event, context):
    """
    A Lambda function that acts as a REQUEST-type API Gateway authorizer.
    It checks if the zoom level in the request URL path is supported.
    """
    try:
        # Get the full path from the event.
        # Example: '/min/19/77033/97566.jpg'
        full_path = event.get('path', '')

        # Split the path into parts after stripping any leading/trailing slashes.
        # This results in a list like ['min', '19', '77033', '97566.jpg'].
        path_parts = full_path.strip('/').split('/')

        # We expect the path to have at least two parts after stripping the leading slash
        # ('min' and the zoom level).
        if len(path_parts) < 2:
            logger.warning("Denied: Path is too short to contain a zoom "
                           "level.")
            # Return a Deny policy if the URL format is not as expected.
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

        # The zoom level is at index 1 in the list of path parts.
        # For '/min/19/...' -> path_parts[1] is '19'.
        zoom_level_str = path_parts[1]
        zoom_level = int(zoom_level_str)

        # Define the explicitly supported zoom levels.
        supported_zoom_levels = [18, 19]

        # Check if the extracted zoom level is in the supported list.
        if zoom_level not in supported_zoom_levels:
            # If the zoom level is not supported, return a Deny policy.
            logger.warning("Rejected request for unsupported zoom level: "
                           f"{zoom_level}")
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
        else:
            # If the zoom level is supported, return an Allow policy.
            logger.info(f"Allowed request for zoom level: {zoom_level}")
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
