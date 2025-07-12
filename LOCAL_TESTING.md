# Local Testing Guide

## Prerequisites

1. **Docker Desktop** - Download and install from [docker.com](https://www.docker.com/products/docker-desktop/)
2. **Git** - To clone/download the project
3. **AWS CLI** - Configured with credentials for S3 access

## Quick Start

### Test Lambda Function Locally

**Step 1: Install RIE locally**

```powershell
Invoke-WebRequest -OutFile "$env:USERPROFILE\.aws-lambda-rie\aws-lambda-rie" https://github.com/aws/aws-lambda-runtime-interface-emulator/releases/latest/download/aws-lambda-rie
```

**Step 2: Build the container**

```bash
docker build --platform linux/amd64 --provenance=false -t lidar-tile-generator .
```

**Step 3: Run with RIE (IMPORTANT: --entrypoint must come BEFORE image name)**

**CRITICAL: Pass AWS credentials as environment variables (required for conda environment)**

```powershell
# Use environment variables for AWS credentials (required for conda environments)
docker run -d -v "$env:USERPROFILE\.aws-lambda-rie:/aws-lambda" -p 9000:8080 --entrypoint /aws-lambda/aws-lambda-rie -e AWS_ACCESS_KEY_ID=your_access_key_id -e AWS_SECRET_ACCESS_KEY=your_secret_access_key -e AWS_DEFAULT_REGION=us-east-2 -e CLOUDFRONT_DOMAIN=your-cloudfront-domain.cloudfront.net lidar-tile-generator conda run -n lidar python -m awslambdaric lidar_tile_generator.lambda_handler
```

**Note**:

- Replace `your_access_key_id`, `your_secret_access_key`, and `your-cloudfront-domain.cloudfront.net` with your actual values
- The conda environment requires environment variables for AWS credentials (file mounting and AWS_PROFILE don't work)
- The Lambda function requires AWS credentials to access S3 for tile caching

**Step 4: Test the Lambda function**

```bash
python test_lambda_local.py
```

This tests the **exact same Lambda function** that will run on AWS, using the Runtime Interface Emulator.

**Note**: AWS credentials are mounted into the container for S3 access. The function will generate tiles and save them to S3 for caching.

### Interactive Shell for Debugging

```bash
# Get an interactive shell in the same container
docker-compose run shell

# Inside the container, you can:
python -c "from lidar_tile_generator import lambda_handler; print('Lambda handler imported successfully')"
```

## What the Test Does

The local test will:

1. **Start Lambda container** - Runs the exact same container that will be deployed to AWS
2. **Use Runtime Interface Emulator** - Simulates AWS Lambda environment locally
3. **Test Lambda handler** - Calls the actual `lambda_handler` function with API Gateway events
4. **Generate tiles** - Creates sample tiles using multiple grid methods
5. **Save test images** - Creates `test_lambda_tile.jpg` files you can view
6. **Save to S3** - Caches tiles in S3 for future requests

**What this test verifies:**

- ✅ Lambda function works correctly
- ✅ API Gateway event parsing
- ✅ Multiple grid methods (min, idw)
- ✅ Geospatial dependencies (PDAL, GDAL) are installed
- ✅ LIDAR data download and processing
- ✅ S3 integration and caching
- ✅ HTTP response formatting

**What this test does NOT verify:**

- ❌ CloudFront/API Gateway integration
- ❌ Production deployment behavior
- ❌ Load testing or performance

This test verifies the Lambda function works in the exact same environment as AWS Lambda.

## Expected Output

The test runs two scenarios:

### 1. Normal tile request (Statue of Liberty area)
```text
============================================================
Testing: Normal tile request (Statue of Liberty)
============================================================
Event: {
  "pathParameters": {
    "grid_method": "min",
    "zoom": "18",
    "x": "77154",
    "y": "98583.jpg"
  },
  "httpMethod": "GET",
  "path": "/min/18/77154/98583.jpg",
  "headers": {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
  }
}
✅ Lambda function executed successfully!
Status Code: 200
Headers: {'Content-Type': 'image/jpeg', 'Content-Encoding': 'base64', 'Access-Control-Allow-Origin': '*', 'Access-Control-Allow-Methods': 'GET, OPTIONS', 'Access-Control-Allow-Headers': 'Content-Type', 'Cache-Control': 'public, max-age=86400'}
✅ Response is base64 encoded (tile data)
✅ Tile saved as test_lambda_tile.jpg (11620 bytes)
```

### 2. No data tile request (Null Island, outside US)
```text
============================================================
Testing: No data tile request (Null Island, outside US)
============================================================
Event: {
  "pathParameters": {
    "grid_method": "idw",
    "zoom": "18",
    "x": "0",
    "y": "0.jpg"
  },
  "httpMethod": "GET",
  "path": "/idw/18/0/0.jpg",
  "headers": {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
  }
}
✅ Lambda function executed successfully!
Status Code: 302
Headers: {'Location': 'https://your-cloudfront-domain.cloudfront.net/no_data.jpg', 'Cache-Control': 'public, max-age=86400', 'Access-Control-Allow-Origin': '*', 'Access-Control-Allow-Methods': 'GET, OPTIONS', 'Access-Control-Allow-Headers': 'Content-Type'}
✅ Redirect response (no data tile)
Location: https://your-cloudfront-domain.cloudfront.net/no_data.jpg
```

**Success indicators:**

- Status Code: 200 (for valid tiles) or 302 (for no data)
- Response is base64 encoded (tile data) or redirect (no data)
- Tile file created with size > 0 bytes (for valid tiles)

## Container Architecture

```text
┌─────────────────────────────────────────────────────────────┐
│                    Your Local Machine                       │
├─────────────────────────────────────────────────────────────┤
│  ┌─────────────────┐    ┌─────────────────┐                │
│  │   Docker Run    │    │   Lambda        │                │
│  │   with RIE      │───►│   Container     │                │
│  └─────────────────┘    └─────────────────┘                │
│                                   │                        │
│                                   ▼                        │
│                          ┌─────────────────┐                │
│                          │  Runtime        │                │
│                          │  Interface      │                │
│                          │  Emulator       │                │
│                          └─────────────────┘                │
│                                   │                        │
│                                   ▼                        │
│                          ┌─────────────────┐                │
│                          │  lambda_handler │                │
│                          │  Function       │                │
│                          └─────────────────┘                │
│                                   │                        │
│                                   ▼                        │
│                          ┌─────────────────┐                │
│                          │  test_lambda_   │                │
│                          │  tile.jpg       │                │
│                          └─────────────────┘                │
└─────────────────────────────────────────────────────────────┘
```

## Troubleshooting

### Container Issues

- Make sure Docker Desktop is running
- Try `docker system prune` if you run out of space
- Check Docker Desktop settings for memory allocation (recommend 4GB+)

### Build Issues

- The first build will take 10-20 minutes (downloading base images)
- Subsequent builds will be faster
- **Platform requirement**: Must use `--platform linux/amd64` because mercantile/geopandas only support x86_64 (GDAL/PDAL support ARM64 but Python wrappers don't)
- Check Docker logs: `docker logs <container_id>`

### Connection Issues

If you get connection errors:

```bash
# Make sure the Lambda container is running
docker ps

# Check if the container is listening on port 9000
docker logs <container_id>
```

### Logging Tips

Python logs (including lines like `INFO: ... total time:` or `INFO: ... completed in`) are written to standard error. By launching the container with:

```bash
conda run --no-capture-output -n lidar python -m awslambdaric lidar_tile_generator.lambda_handler
```

(the `--no-capture-output` flag) the logs stream directly to the AWS Lambda Runtime Interface Emulator and end up in `docker logs`.

The supplied `test_lambda.bat` shows the last 200 lines of logs after each test so you can review timing and any other diagnostic information.

If you want real-time streaming logs instead, start the container interactively:

```powershell
docker run -it --name lidar-tile-generator-debug -v "$env:USERPROFILE\.aws-lambda-rie:/aws-lambda" -p 9000:8080 --entrypoint /aws-lambda/aws-lambda-rie <env vars> lidar-tile-generator conda run --no-capture-output -n lidar python -m awslambdaric lidar_tile_generator.lambda_handler
```

### Docker Command Syntax

**IMPORTANT**: The `--entrypoint` flag must come BEFORE the image name:

```bash
# CORRECT:
docker run -d -v "$env:USERPROFILE\.aws-lambda-rie:/aws-lambda" -v "$env:USERPROFILE\.aws:/root/.aws" -p 9000:8080 --entrypoint /aws-lambda/aws-lambda-rie lidar-tile-generator conda run -n lidar python -m awslambdaric lidar_tile_generator.lambda_handler

# WRONG (will cause "executable file not found" error):
docker run -d -v "$env:USERPROFILE\.aws-lambda-rie:/aws-lambda" -p 9000:8080 lidar-tile-generator --entrypoint /aws-lambda/aws-lambda-rie "conda run -n lidar python -m awslambdaric lidar_tile_generator.lambda_handler"
```

### AWS Credentials

For local testing, AWS credentials are mounted into the container:

```powershell
-v "$env:USERPROFILE\.aws:/root/.aws"
```

This allows the Lambda function to:

- Access S3 for tile caching
- Generate and save tiles successfully
- Test the complete workflow locally

**If you see "Unable to locate credentials" errors:**

- Make sure AWS CLI is configured: `aws configure list`
- **SOLUTION**: The conda environment requires AWS credentials as environment variables. Use the PowerShell script above to read credentials from files and pass them as environment variables
- **DO NOT** use credentials file mounting (`-v "$env:USERPROFILE\.aws:/root/.aws"`) - it doesn't work with conda environments
- The Lambda function requires AWS credentials to access S3 for tile caching

### PDAL Warnings

You may see warnings like:

```
(PDAL Error) Can't load library libpdal_plugin_reader_draco.so
```

**These warnings are harmless** - draco is an optional compression plugin that PDAL can use but isn't required for our tile generation.

### Import Issues

If you get import errors:

```bash
# Make sure you're in the right directory
cd "LIDAR tile server"

# Try the interactive shell for debugging
docker-compose run shell
```

## Development Workflow

1. **Test Lambda function**: Run the docker run command above + `python test_lambda_local.py`
2. **Edit code**: Modify `lidar_tile_generator.py`
3. **Rebuild**: `docker build -t lidar-tile-generator .` (if needed)
4. **Test again**: Run the docker run command + `python test_lambda_local.py`
5. **Debug**: `docker-compose run shell` for interactive debugging

## Files Created

- `test_lambda_tile.jpg` - Generated test tile
- Docker images (can be cleaned up with `docker system prune`)

## Next Steps

If local testing works:

1. **Deploy to AWS** - Follow `DEPLOYMENT.md`
2. **Test with real coordinates** - Update `test_lambda_local.py` with your areas
3. **Optimize performance** - Adjust memory/timeout settings

## Advantages of RIE Testing

- ✅ **Identical environment**: Local RIE testing = AWS Lambda
- ✅ **Real Lambda testing**: Tests the actual `lambda_handler` function
- ✅ **API Gateway simulation**: Tests with real API Gateway events
- ✅ **Easy debugging**: Same container, same behavior
- ✅ **Complete workflow**: Tests tile generation, S3 caching, and response formatting
