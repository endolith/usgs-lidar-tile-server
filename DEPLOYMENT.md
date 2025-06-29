# AWS Lambda Deployment Guide

## Prerequisites

- Docker installed and running
- AWS CLI configured with credentials
- S3 bucket `endolith-usgs-lidar-tiles` created
- **IAM permissions** for ECR and Lambda (see below)

## Required IAM Permissions

Your IAM user needs these permissions for deployment:

### ECR Permissions

```json
{
    "Version": "2012-10-17",
    "Statement": [
        {
            "Effect": "Allow",
            "Action": "ecr:GetAuthorizationToken",
            "Resource": "*"
        },
        {
            "Effect": "Allow",
            "Action": [
                "ecr:BatchCheckLayerAvailability",
                "ecr:GetDownloadUrlForLayer",
                "ecr:GetRepositoryPolicy",
                "ecr:DescribeRepositories",
                "ecr:ListImages",
                "ecr:DescribeImages",
                "ecr:BatchGetImage",
                "ecr:InitiateLayerUpload",
                "ecr:UploadLayerPart",
                "ecr:CompleteLayerUpload",
                "ecr:PutImage"
            ],
            "Resource": "arn:aws:ecr:us-east-2:YOUR_ACCOUNT_ID:repository/lidar-tile-generator"
        }
    ]
}
```

**Quick fix**: Attach the `AmazonEC2ContainerRegistryPowerUser` policy to your IAM user.

### Lambda Permissions

```json
{
    "Version": "2012-10-17",
    "Statement": [
        {
            "Effect": "Allow",
            "Action": [
                "lambda:CreateFunction",
                "lambda:UpdateFunctionCode",
                "lambda:UpdateFunctionConfiguration",
                "lambda:GetFunction",
                "lambda:ListFunctions"
            ],
            "Resource": "*"
        }
    ]
}
```

**Quick fix**: Attach the `AWSLambda_FullAccess` policy to your IAM user.

## Step 1: Test Locally First

**Always test your Lambda function locally before deploying:**

See [LOCAL_TESTING.md](LOCAL_TESTING.md) for complete local testing instructions.

## Step 2: Get Your AWS Account ID

Run this command to get your Account ID (the 12-digit number):

```bash
aws sts get-caller-identity
```

You'll see output like:

```json
{
    "UserId": "AIDACKCEVSQ6C2EXAMPLE",
    "Account": "123456789012",
    "Arn": "arn:aws:iam::123456789012:user/your-username"
}
```

**Use the "Account" value** (123456789012) in the commands below, not the "UserId".

## Step 3: Build and Push to ECR

```bash
# Login to ECR (replace 123456789012 with your Account ID)
aws ecr get-login-password --region us-east-2 | docker login --username AWS --password-stdin 123456789012.dkr.ecr.us-east-2.amazonaws.com

# Create ECR repository
aws ecr create-repository --repository-name lidar-tile-generator

# Build and tag the image (IMPORTANT: --provenance=false fixes Lambda compatibility)
docker build --platform linux/amd64 --provenance=false -t lidar-tile-generator .
docker tag lidar-tile-generator:latest 123456789012.dkr.ecr.us-east-2.amazonaws.com/lidar-tile-generator:latest

# Push to ECR
docker push 123456789012.dkr.ecr.us-east-2.amazonaws.com/lidar-tile-generator:latest
```

**Example with actual account ID:**

```bash
docker build --platform linux/amd64 --provenance=false -t lidar-tile-generator .
docker tag lidar-tile-generator:latest YOUR_ACCOUNT_ID.dkr.ecr.us-east-2.amazonaws.com/lidar-tile-generator:latest
docker push YOUR_ACCOUNT_ID.dkr.ecr.us-east-2.amazonaws.com/lidar-tile-generator:latest
```

**Why `--provenance=false` is needed**: Newer Docker versions add provenance metadata that AWS Lambda doesn't support. This flag disables that metadata to ensure Lambda compatibility.

## Step 4: Create Lambda Function

```bash
# Create Lambda function using container image (replace 123456789012 with your Account ID)
aws lambda create-function \
  --function-name lidar-tile-generator \
  --package-type Image \
  --code ImageUri=123456789012.dkr.ecr.us-east-2.amazonaws.com/lidar-tile-generator:latest \
  --role arn:aws:iam::123456789012:role/lambda-execution-role \
  --timeout 900 \
  --memory-size 3008 \
  --environment Variables='{S3_BUCKET_NAME=endolith-usgs-lidar-tiles}'
```

**Important**: The Lambda handler function is `lidar_tile_generator.lambda_handler`

## Step 5: Create IAM Role

Create an IAM role with these permissions:

### Option 1: Create Custom Policy (Recommended)

Create a policy named `LidarTileLambdaS3WritePolicy`:

```json
{
    "Version": "2012-10-17",
    "Statement": [
        {
            "Effect": "Allow",
            "Action": [
                "s3:GetObject",
                "s3:PutObject",
                "s3:ListBucket"
            ],
            "Resource": [
                "arn:aws:s3:::endolith-usgs-lidar-tiles",
                "arn:aws:s3:::endolith-usgs-lidar-tiles/*"
            ]
        },
        {
            "Effect": "Allow",
            "Action": [
                "logs:CreateLogGroup",
                "logs:CreateLogStream",
                "logs:PutLogEvents"
            ],
            "Resource": "arn:aws:logs:*:*:*"
        }
    ]
}
```

Then create a role named `lidar-tile-generator-lambda-role` with:

- **Trusted entity**: AWS service → Lambda
- **Permissions**:
  - `AWSLambdaBasicExecutionRole` (for CloudWatch logs)
  - `LidarTileLambdaS3WritePolicy` (for S3 access)

### Option 2: Use Basic Role (Alternative)

If you prefer to use the basic Lambda execution role and add S3 permissions separately:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": [
        "logs:CreateLogGroup",
        "logs:CreateLogStream",
        "logs:PutLogEvents"
      ],
      "Resource": "arn:aws:logs:*:*:*"
    },
    {
      "Effect": "Allow",
      "Action": [
        "s3:GetObject",
        "s3:PutObject",
        "s3:HeadObject"
      ],
      "Resource": "arn:aws:s3:::endolith-usgs-lidar-tiles/*"
    }
  ]
}
```

## Step 5.5: Create Lambda Authorizer (Optional Performance Optimization)

To reject invalid zoom levels before Lambda invocation (faster response times):

**Create the Authorizer Lambda Function:**

1. **Go to Lambda Console** → **Create function**
2. **Basic Information**:
   - **Function name**: `ZoomLevelAuthorizer`
   - **Runtime**: `Python 3.10` or `Python 3.11`
   - **Architecture**: `x86_64`
   - **Execution role**: `Create a new role with basic Lambda permissions`

3. **Add the authorizer code** (see `zoom_level_authorizer.py` in this repo)

4. **Create IAM Policy** for API Gateway to invoke the authorizer:
   ```json
   {
       "Version": "2012-10-17",
       "Statement": [
           {
               "Effect": "Allow",
               "Action": "lambda:InvokeFunction",
               "Resource": "arn:aws:lambda:us-east-2:YOUR_ACCOUNT_ID:function:ZoomLevelAuthorizer",
               "Condition": {
                   "ArnLike": {
                       "AWS:SourceArn": "arn:aws:execute-api:us-east-2:YOUR_ACCOUNT_ID:*"
                   }
               }
           }
       ]
   }
   ```

5. **Attach policy** to the authorizer's execution role

**Create API Gateway Authorizer:**

1. **Go to API Gateway Console** → **Authorizers**
2. **Create Authorizer**:
   - **Authorizer name**: `ZoomLevelAuthorizer`
   - **Authorizer type**: `Lambda`
   - **Lambda function**: Select `ZoomLevelAuthorizer`
   - **Lambda invoke role**: Select your role
   - **Lambda event payload**: `Request`
   - **Identity sources**: `zoom` (Query string)
   - **Authorization caching TTL**: `300 seconds`

**Apply Authorizer to Method:**

1. **Go to your GET method** → **Method Request**
2. **Authorization**: Select `ZoomLevelAuthorizer`
3. **Deploy API**

This will reject requests with invalid zoom levels (anything not 18 or 19) before the main Lambda function is invoked, improving performance and reducing costs.

## Step 6: Create API Gateway

**Go to the AWS API Gateway Console:**

1. Open AWS Console
2. Go to API Gateway
3. Click "Create API"
4. Choose "REST API" (not HTTP API)
5. Click "Build"

**API Settings:**

- **API name**: `lidar-tile-generator-api`
- **Description**: `API for LIDAR tile generation via Lambda`
- **Endpoint Type**: Regional

**Create the resource hierarchy:**

**First resource ({grid_method}):**

1. Select `/` in the Resource Path dropdown
2. Click "Actions" → "Create Resource"
3. **Resource Name**: `{grid_method}`
4. Check "Enable API Gateway CORS"
5. Click "Create Resource"

**Second resource ({zoom}):**

1. Select `/{grid_method}/` in the Resource Path dropdown
2. Click "Actions" → "Create Resource"
3. **Resource Name**: `{zoom}`
4. Check "Enable API Gateway CORS"
5. Click "Create Resource"

**Third resource ({x}):**

1. Select `/{grid_method}/{zoom}/` in the Resource Path dropdown
2. Click "Actions" → "Create Resource"
3. **Resource Name**: `{x}`
4. Check "Enable API Gateway CORS"
5. Click "Create Resource"

**Fourth resource ({y}):**

1. Select `/{grid_method}/{zoom}/{x}/` in the Resource Path dropdown
2. Click "Actions" → "Create Resource"
3. **Resource Name**: `{y}`
4. Check "Enable API Gateway CORS"
5. Click "Create Resource"

This creates the complete path structure: `/{grid_method}/{zoom}/{x}/{y}` which will match URLs like `/idw/18/77028/97566.jpg`. The `.jpg` extension is included in the `{y}` parameter and handled by the Lambda function.

**Create the GET method:**

1. Select the `{y}` resource in your resource tree
2. Click "Actions" → "Create Method"
3. Select "GET" from the dropdown
4. Click the checkmark ✓
5. **Integration settings**:
   - **Integration type**: Lambda Function
   - **Lambda Function**: `lidar-tile-generator`
   - **Lambda Proxy integration**: ✅ Check this box
   - **Grant API Gateway permission**: ✅ Check this box
6. Click "Save"

**Add Request Validation (Optional but Recommended):**

To reject invalid requests before Lambda invocation (faster response times):

1. **Go to Method Request settings**:
   - Select the GET method
   - Click "Method Request" in the left panel

2. **Enable Request Validation**:
   - **Request Validator**: Select "Validate query string parameters and headers"
   - **Request Model**: Leave blank (not needed for validation)

3. **Configure Path Parameter Validation**:
   - **{grid_method}**:
     - **Required**: ✅ Check
     - **Caching**: ❌ Uncheck
   - **{zoom}**:
     - **Required**: ✅ Check
     - **Caching**: ❌ Uncheck
   - **{x}**:
     - **Required**: ✅ Check
     - **Caching**: ❌ Uncheck
   - **{y}**:
     - **Required**: ✅ Check
     - **Caching**: ❌ Uncheck

4. **Add Parameter Constraints** (Optional):
   - For **{grid_method}**: Add regex pattern `^(min|max|mean|idw)$`
   - For **{zoom}**: Add regex pattern `^(18|19)$`
   - For **{x}**: Add regex pattern `^\d+$`
   - For **{y}**: Add regex pattern `^\d+\.jpg$`

This will reject invalid requests with 400 errors before Lambda is invoked, saving costs and improving response times.

**Advanced: Custom Request Validator (Optional):**

For more complex validation rules, you can create a custom request validator:

1. **Go to API Gateway Console** → **Validators**
2. **Create Validator**:
   - **Validator Name**: `lidar-tile-validator`
   - **Validate Request Body**: ❌ Uncheck
   - **Validate Request Parameters**: ✅ Check
   - **Validate Request Headers**: ❌ Uncheck

3. **Apply to Method**:
   - Go back to your GET method
   - **Method Request** → **Request Validator**: Select your custom validator

This approach gives you more control over validation rules and error messages.

**Alternative: Lambda Authorizer (Most Flexible):**

For maximum control over validation, you can create a Lambda Authorizer:

1. **Create Authorizer Lambda**:
   ```python
   def lambda_handler(event, context):
       # Extract path parameters
       path_params = event.get('pathParameters', {})
       grid_method = path_params.get('grid_method')
       zoom = path_params.get('zoom')
       x = path_params.get('x')
       y = path_params.get('y')

       # Validate parameters
       valid_methods = ['min', 'max', 'mean', 'idw']
       valid_zooms = ['18', '19']

       if grid_method not in valid_methods:
           raise Exception('Invalid grid_method')
       if zoom not in valid_zooms:
           raise Exception('Invalid zoom level')
       if not x.isdigit():
           raise Exception('Invalid x coordinate')
       if not y.endswith('.jpg') or not y[:-4].isdigit():
           raise Exception('Invalid y coordinate')

       # Return allow policy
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
   ```

2. **Configure API Gateway**:
   - **Method Request** → **Authorization**: Select your authorizer
   - **Authorization Caching**: Enable for better performance

This approach provides the most flexibility but adds complexity.

**Deploy the API:**

1. Click "Actions" → "Deploy API"
2. **Deployment stage**: Create new stage
3. **Stage name**: `prod`
4. Click "Deploy"

Your API will be available at: `https://YOUR_API_ID.execute-api.us-east-2.amazonaws.com/prod`

**Test your API Gateway:**
Test the API directly to verify it's working:

- URL: `https://h102z86dm4.execute-api.us-east-2.amazonaws.com/prod/idw/18/77028/97566.jpg`
- Expected: Returns a JPG image or base64-encoded image data

**Success indicators:**

- ✅ Status Code: 200
- ✅ Content-Type: image/jpeg
- ✅ Base64-encoded image data in response body
- ✅ Direct URL serves the image correctly

## Step 7: Create CloudFront Distribution

1. Origin: S3 bucket `endolith-usgs-lidar-tiles`
2. Origin Group: Add API Gateway as failover origin
3. Cache behavior: Forward missing objects to Lambda

## Configuration

### Environment Variables

Set these in Lambda:

- `S3_BUCKET_NAME`: endolith-usgs-lidar-tiles

### Lambda Settings

- **Memory**: 3008 MB (maximum for better performance)
- **Timeout**: 900 seconds (15 minutes)
- **Handler**: `lidar_tile_generator.lambda_handler`

## Troubleshooting

### Permission Errors

- **ECR Access Denied**: Add ECR permissions to your IAM user
- **Lambda Access Denied**: Add Lambda permissions to your IAM user
- **S3 Access Denied**: Verify S3 bucket permissions

### Lambda Image Compatibility Error

**Error**: "The image manifest, config or layer media type for the source image is not supported"

**Cause**: Newer Docker versions add provenance metadata that AWS Lambda doesn't support.

**Solution**: Use the `--provenance=false` flag when building:

```bash
docker build --platform linux/amd64 --provenance=false -t lidar-tile-generator .
```

**Alternative**: Set environment variable before building:

```bash
export BUILDX_NO_DEFAULT_ATTESTATIONS=1
docker build --platform linux/amd64 -t lidar-tile-generator .
```

**Verify**: After pushing to ECR, check that:

- Architecture shows `amd64` (not `linux/amd64`)
- Image manifest type is single image (not multi-architecture)

### API Gateway Internal Server Error

**Error**: `{"message": "Internal server error"}` from API Gateway

**Cause**: Lambda function is failing or timing out.

**Debug steps**:

1. **Check CloudWatch logs**:
   - Go to CloudWatch → Log groups
   - Find `/aws/lambda/lidar-tile-generator`
   - Check the latest log stream for errors

2. **Common causes**:
   - Lambda timeout (tile generation takes too long)
   - Memory issues (not enough RAM for geospatial processing)
   - Missing environment variables
   - S3 permissions issues

3. **Test Lambda directly**:
   - Go to Lambda console → Functions → lidar-tile-generator
   - Click "Test" tab
   - Create test event with your path parameters
   - Run test to see detailed error messages

**Important**: When testing Lambda directly, use the test event format from `test_events/tile_request.json`:

```json
{
  "pathParameters": {
    "grid_method": "idw",
    "zoom": "18",
    "x": "77028",
    "y": "97566.jpg"
  },
  "httpMethod": "GET",
  "path": "/idw/18/77028/97566.jpg",
  "headers": {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
  }
}
```

**Note**: The `y` parameter must include the `.jpg` extension (e.g., `"97566.jpg"`), not just the number. This matches how API Gateway passes the parameter.

### API Gateway Path Parameter Issues

**Error**: Lambda receives `y` parameter with `.jpg` extension (e.g., "97566.jpg")

**Cause**: This is the expected behavior. API Gateway includes file extensions in path parameters when using individual path parameter resources.

**Solution**: The Lambda function is designed to handle this correctly. It extracts the y coordinate and validates the file extension. This approach allows for future support of different image formats (PNG, WebP, etc.) without changing the API Gateway configuration.

**Current Support**: Only `.jpg` files are currently supported. Requests for other formats (`.png`, `.webp`, etc.) will return a 400 error with a clear message.

## Advantages of Single Container Approach

- ✅ **One image**: Same container for local testing and AWS deployment
- ✅ **Identical environments**: Local RIE testing = AWS Lambda
- ✅ **Simple workflow**: Build once, test locally, deploy to AWS
- ✅ **Easy debugging**: Run exact same container locally with RIE
- ✅ **Pre-built geospatial libraries**: GDAL, PDAL, etc. included

## Lambda Function Settings

Based on your Lambda creation form, here are the **correct settings**:

### Basic Information

- **Function name**: `lidar-tile-generator`
- **Container image URI**: `YOUR_ACCOUNT_ID.dkr.ecr.us-east-2.amazonaws.com/lidar-tile-generator:latest`
- **Architecture**: `x86_64` (matches your amd64 container)

### Permissions

- **Execution role**: Create a new role with basic Lambda permissions
- **Role name**: Auto-generated (like `lidar-tile-generator-role-xxxxx`)

### Additional Configurations

#### Function URL

- **Enable**: ❌ **NO** - You don't need a function URL
- **Why**: Your Lambda is called by API Gateway, not directly by users

#### VPC

- **Enable**: ❌ **NO** - Not needed for this use case

#### Security & Governance

- **Tags**: Optional, but recommended for cost tracking

### Important Notes

1. **No Function URL needed** - Your Lambda is called by API Gateway, not users directly
2. **Authentication handled by API Gateway** - Set to NONE in API Gateway (as explained in the deployment guide)
3. **The "public" warning** in the form refers to function URLs, which you're not using
4. **Your Lambda is secure** because it's only accessible through API Gateway, which is called by CloudFront

### What Happens

1. User requests tile from CloudFront
2. CloudFront checks S3 bucket
3. If tile doesn't exist, CloudFront calls API Gateway
4. API Gateway calls your Lambda function
5. Lambda generates tile and saves to S3
6. CloudFront serves tile to user

The Lambda function itself is never directly accessible to users - it's only called by AWS services (CloudFront → API Gateway → Lambda).
