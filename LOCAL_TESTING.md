# Local Testing Guide

## Prerequisites

1. **Docker Desktop** - Download and install from [docker.com](https://www.docker.com/products/docker-desktop/)
2. **Git** - To clone/download the project
3. **AWS CLI** (optional) - For S3 testing

## Quick Start

### Test Lambda Function Locally

```bash
# Start the Lambda container with Runtime Interface Emulator (RIE)
docker-compose up lambda

# In another terminal, test the Lambda function
python test_lambda_local.py
```

This tests the **exact same Lambda function** that will run on AWS, using the Runtime Interface Emulator.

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

## Container Architecture

```text
┌─────────────────────────────────────────────────────────────┐
│                    Your Local Machine                       │
├─────────────────────────────────────────────────────────────┤
│  ┌─────────────────┐    ┌─────────────────┐                │
│  │   Docker Compose│    │   Lambda        │                │
│  │   up lambda     │───►│   Container     │                │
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
- Check Docker logs: `docker-compose logs lambda`

### Connection Issues

If you get connection errors:

```bash
# Make sure the Lambda container is running
docker-compose up lambda

# Check if the container is listening on port 9000
docker-compose ps
```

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

1. **Test Lambda function**: `docker-compose up lambda` + `python test_lambda_local.py`
2. **Edit code**: Modify `lidar_dsm_tile_server.py`
3. **Rebuild**: `docker-compose build lambda` (if needed)
4. **Test again**: `docker-compose up lambda` + `python test_lambda_local.py`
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
