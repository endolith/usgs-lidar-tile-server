import json

def lambda_handler(event, context):
    try:
        # Get the full path from the event.
        # This will be something like '/min/19/77033/97566.jpg'
        full_path = event.get('path', '')

        # Split the path into parts.
        # This will result in a list like ['min', '19', '77033', '97566.jpg']
        path_parts = full_path.strip('/').split('/')

        # Corrected: Zoom is at index 1 in the list
        if len(path_parts) < 2:
            print("Denied: Path is too short to contain a zoom level.")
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

        zoom_level_str = path_parts[1]
        zoom_level = int(zoom_level_str)

        # Define your supported zoom levels
        supported_zoom_levels = [18, 19]

        # Check if the zoom level is supported
        if zoom_level not in supported_zoom_levels:
            # Reject the request.
            print(f"Rejected request for unsupported zoom level: {zoom_level}")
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
            # Allow the request to proceed to the Lambda function
            print(f"Allowed request for zoom level: {zoom_level}")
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
        # Deny the request if the URL format is invalid
        print(f"Denied request due to invalid data format: {e}")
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
