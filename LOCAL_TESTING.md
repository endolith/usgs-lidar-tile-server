# Local Testing Guide

## Prerequisites

1. **Docker Desktop** - Download and install from [docker.com](https://www.docker.com/products/docker-desktop/)
2. **Git** - To clone/download the project
3. **AWS CLI** (optional) - For S3 testing

## Quick Start

### Test Lambda Function Locally

**Step 1: Install RIE locally**

```powershell
Invoke-WebRequest -OutFile "$env:USERPROFILE\.aws-lambda-rie\aws-lambda-rie" https://github.com/aws/aws-lambda-runtime-interface-emulator/releases/latest/download/aws-lambda-rie
```

**Step 2: Build the container**

```bash
docker build -t lidar-tile-server .
```

**Step 3: Run with RIE (IMPORTANT: --entrypoint must come BEFORE image name)**

```powershell
docker run -d -v "$env:USERPROFILE\.aws-lambda-rie:/aws-lambda" -p 9000:8080 --entrypoint /aws-lambda/aws-lambda-rie lidar-tile-server conda run -n lidar python -m awslambdaric lidar_dsm_tile_server.lambda_handler
```

**Step 4: Test the Lambda function**

```bash
python test_lambda_local.py
```

This tests the **exact same Lambda function** that will run on AWS, using the Runtime Interface Emulator.

**Note**: You may see "Unable to locate credentials" errors locally - this is expected since AWS credentials aren't configured for local testing. The function will still execute correctly.

### Interactive Shell for Debugging

```bash
# Get an interactive shell in the same container
docker-compose run shell

# Inside the container, you can:
python -c "from lidar_dsm_tile_server import lambda_handler; print('Lambda handler imported successfully')"
```

## What the Test Does

The local test will:

1. **Start Lambda container** - Runs the exact same container that will be deployed to AWS
2. **Use Runtime Interface Emulator** - Simulates AWS Lambda environment locally
3. **Test Lambda handler** - Calls the actual `lambda_handler` function with API Gateway events
4. **Generate tiles** - Creates sample tiles using multiple grid methods
5. **Save test images** - Creates `test_lambda_tile.jpg` files you can view

**What this test verifies:**

- ✅ Lambda function works correctly
- ✅ API Gateway event parsing
- ✅ Multiple grid methods (min, max, idw)
- ✅ Geospatial dependencies (PDAL, GDAL) are installed
- ✅ LIDAR data download and processing
- ✅ S3 integration (if configured)
- ✅ HTTP response formatting

**What this test does NOT verify:**

- ❌ CloudFront/API Gateway integration
- ❌ Production deployment behavior
- ❌ Load testing or performance

This test verifies the Lambda function works in the exact same environment as AWS Lambda.

## Expected Output

```text
Testing Lambda function locally...
Event: {
  "pathParameters": {
    "grid_method": "idw",
    "zoom": "18",
    "x": "77028",
    "y": "97566"
  },
  "httpMethod": "GET",
  "path": "/idw/18/77028/97566.jpg",
  "headers": {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
  }
}
✅ Lambda function executed successfully!
Status Code: 200
Headers: {'Access-Control-Allow-Origin': '*', 'Access-Control-Allow-Methods': 'GET, OPTIONS', 'Access-Control-Allow-Headers': 'Content-Type', 'Cache-Control': 'public, max-age=86400', 'Content-Type': 'image/jpeg', 'Content-Encoding': 'base64'}
✅ Response is base64 encoded (tile data)
✅ Tile saved as test_lambda_tile.jpg (37817 bytes)
```

**Note**: You may see Status Code: 500 with "Unable to locate credentials" - this is expected for local testing without AWS credentials.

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
- Check Docker logs: `docker logs <container_id>`

### Connection Issues

If you get connection errors:

```bash
# Make sure the Lambda container is running
docker ps

# Check if the container is listening on port 9000
docker logs <container_id>
```

### Docker Command Syntax

**IMPORTANT**: The `--entrypoint` flag must come BEFORE the image name:

```bash
# CORRECT:
docker run -d -v "$env:USERPROFILE\.aws-lambda-rie:/aws-lambda" -p 9000:8080 --entrypoint /aws-lambda/aws-lambda-rie lidar-tile-server conda run -n lidar python -m awslambdaric lidar_dsm_tile_server.lambda_handler

# WRONG (will cause "executable file not found" error):
docker run -d -v "$env:USERPROFILE\.aws-lambda-rie:/aws-lambda" -p 9000:8080 lidar-tile-server --entrypoint /aws-lambda/aws-lambda-rie "conda run -n lidar python -m awslambdaric lidar_dsm_tile_server.lambda_handler"
```

### AWS Credentials

For local testing, you may see "Unable to locate credentials" errors. This is expected since:

- Local testing doesn't have AWS credentials configured
- The function will still execute and test the core logic
- S3 operations will fail, but that's expected for local testing
- On AWS Lambda, credentials are automatically provided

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
2. **Edit code**: Modify `lidar_dsm_tile_server.py`
3. **Rebuild**: `docker build -t lidar-tile-server .` (if needed)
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
