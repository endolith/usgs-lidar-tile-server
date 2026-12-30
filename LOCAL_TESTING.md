# Local Testing Guide

## Prerequisites

1. **Docker Desktop** - Download and install from [docker.com](https://www.docker.com/products/docker-desktop/)
2. **Git** - To clone/download the project
3. **AWS CLI** - Configured with credentials for S3 access

## Testing Options

### Fast offline unit tests

The GitHub Actions `Tests` workflow runs these on every pull request and on pushes to `main`. It creates an isolated `lidar-test` environment from `environment-test.yml` (floating Python 3.11–3.13), distinct from the pinned `environment.yml` used for installed `lidar` environments. Either environment works for an offline run; it needs no Docker, AWS credentials, or network access after dependencies are installed (Python uses a tiny synthetic 3DEP cache):

```bash
# CI-style environment (uses environment-test.yml)
micromamba create -n lidar-test -f environment-test.yml
micromamba run -n lidar-test python -m pytest -q

# Or an existing local lidar environment
conda activate lidar
python -m pip install -r requirements-dev.txt
python -m pytest -q

node --test tests/js/*.test.js
```

### Option 1: Direct Python Testing (Recommended for Development)

#### Prerequisites

- Conda environment with all dependencies (GDAL, PDAL, etc.)
- AWS credentials configured

#### Quick Test

```powershell
# Set required environment variable
$env:SERVER_VERSION="local-test"

# S3_BUCKET_NAME must name a non-production test bucket
$env:S3_BUCKET_NAME="your-test-bucket"

# Test all grid methods
python test_multiple_methods.py
```

This generates tiles directly without Docker, testing the complete pipeline with real LIDAR data. Use a separate test bucket and AWS credentials scoped to that bucket only. The guarded smoke tests (`test_lambda.bat` and `test_lambda_local.py`) refuse to run without an explicit non-production `S3_BUCKET_NAME`; other launch commands must forward the same checked value themselves.

### What it tests

- ✅ All GDAL grid methods (min, max, idw, mean, count, stdev)
- ✅ LIDAR data download and processing
- ✅ DSM processing and high-pass filtering
- ✅ Tile generation and saving
- ✅ EXIF metadata embedding

### Output

- Creates `direct_test_tile_{method}.jpg` files for each grid method
- Saves tiles to `./{method}/18/77154/98583.jpg` directories
- Tests Statue of Liberty area (zoom 18, tile 77154/98583)

### Option 2: Local Flask Server for iD Editor

Use this when you want to inspect rendered tiles live while panning and zooming instead of writing individual test images.

From the repository root with the `lidar` environment activated, set `S3_BUCKET_NAME` to a non-production test bucket (the generator requires it at import time), install Flask, and start the server:

```bash
export S3_BUCKET_NAME="your-test-bucket"
python -m pip install flask
python local_tile_server.py
```

The server listens on all network interfaces on port 5000 and has no authentication. Anyone who can reach the machine on port 5000 can request tiles and trigger point-cloud downloads and rendering, so use it only on a trusted network. Pass `--host 127.0.0.1` to restrict access to the local machine (and use `http://localhost:5000/...` instead of the LAN address). Tiles use the same URL layout as production:

```text
http://<lan-ip>:5000/{grid_method}/{zoom}/{x}/{y}.jpg
```

Point OSM iD Editor's custom background URL at:

```text
http://<lan-ip>:5000/min/{zoom}/{x}/{y}.jpg
```

- Replace `<lan-ip>` with this machine's LAN address. Supported methods are `min`, `max`, `mean`, `idw`, `count`, and `stdev`; supported zooms are 18–19.
- Missing data returns `public/no_data.jpg`; other failures return a text error (for example, HTTP 400 for an unsupported zoom).
- The first run downloads the 3DEP dataset boundary cache into `./3dep_cache.pkl`.
- Generated tiles stay in `./{grid_method}/...`. Delete that directory (for example `rm -rf min`) after changing rendering code so the cached JPEG is regenerated. When testing changes to data processing or filtering, delete both `./pointclouds/` and the affected `./{grid_method}/...` tiles: the generator serves an existing JPEG before it reprocesses the point cloud.
- The server sends `Cache-Control: no-store`, so reloading after regenerating a tile shows the new image.
- If iD is loaded over HTTPS, load iD over HTTP or serve the tiles over HTTPS with trusted certificates:

```bash
mkcert -install
mkcert localhost <lan-ip>
python local_tile_server.py --cert <cert>.pem --key <key>.pem
```

Then use `https://<lan-ip>:5000/...`. `--host` and `--port` can change the listen address and port.

### Option 3: Docker Testing (Recommended for Production Verification)

## Quick Start

### Test Lambda Function Locally (Docker Method)

#### Step 1: Install RIE locally

```powershell
Invoke-WebRequest -OutFile "$env:USERPROFILE\.aws-lambda-rie\aws-lambda-rie" https://github.com/aws/aws-lambda-runtime-interface-emulator/releases/latest/download/aws-lambda-rie
```

#### Step 2: Build the container

```bash
docker build --platform linux/amd64 --provenance=false -t lidar-tile-generator .
```

#### Step 3: Run with RIE (IMPORTANT: --entrypoint must come BEFORE image name)

**CRITICAL: Pass AWS credentials as environment variables (required for conda environment)**

```powershell
# Use environment variables for AWS credentials (required for conda environments)
$env:S3_BUCKET_NAME="your-test-bucket"
docker run -d -v "$env:USERPROFILE\.aws-lambda-rie:/aws-lambda" -p 9000:8080 --entrypoint /aws-lambda/aws-lambda-rie -e AWS_ACCESS_KEY_ID=your_access_key_id -e AWS_SECRET_ACCESS_KEY=your_secret_access_key -e AWS_DEFAULT_REGION=us-east-2 -e CLOUDFRONT_DOMAIN=your-cloudfront-domain.cloudfront.net -e S3_BUCKET_NAME=$env:S3_BUCKET_NAME lidar-tile-generator conda run -n lidar python -m awslambdaric lidar_tile_generator.lambda_handler
```

**Note**:

- Replace `your-test-bucket`, `your_access_key_id`, `your_secret_access_key`, and `your-cloudfront-domain.cloudfront.net` with your actual values. Use a separate test bucket and credentials scoped to it. The container command forwards the same `$env:S3_BUCKET_NAME` that `test_lambda_local.py` checks, and `test_lambda_local.py` refuses a missing or production bucket. The handler also refuses to start if `S3_BUCKET_NAME` is missing.
- The conda environment requires environment variables for AWS credentials (file mounting and AWS_PROFILE don't work)
- The Lambda function requires AWS credentials to access S3 for tile caching

#### Step 4: Test the Lambda function

```bash
python test_lambda_local.py
```

This tests the **exact same Lambda function** that will run on AWS, using the Runtime Interface Emulator.

**Note**: AWS credentials are mounted into the container for S3 access. The function will generate tiles and save them to S3 for caching.

### Run the Lambda Service with Compose

After installing RIE in Step 1, Compose mounts it read-only at `/aws-lambda/aws-lambda-rie` and starts the Lambda handler through the emulator on `127.0.0.1:9000` only.

Before starting the `lambda` service, set a non-production scratch bucket, the CloudFront domain used for no-data redirects, and AWS credentials scoped to that scratch bucket:

```powershell
$env:S3_BUCKET_NAME="your-test-bucket"
$env:CLOUDFRONT_DOMAIN="your-cloudfront-domain.cloudfront.net"
$env:AWS_ACCESS_KEY_ID="your_access_key_id"
$env:AWS_SECRET_ACCESS_KEY="your_secret_access_key"
# If using temporary credentials, also set $env:AWS_SESSION_TOKEN
docker compose up -d lambda
python test_lambda_local.py
```

Compose refuses to start the `lambda` service when `S3_BUCKET_NAME`, `CLOUDFRONT_DOMAIN`, `AWS_ACCESS_KEY_ID`, or `AWS_SECRET_ACCESS_KEY` is missing, and the bucket guard rejects production bucket names. The smoke test verifies that the container publishing port 9000 uses the same test bucket and has a CloudFront domain before sending events.

### Interactive Shell for Debugging

Set `$env:S3_BUCKET_NAME` to a non-production bucket before running Compose commands; Compose refuses missing or production bucket names. The `lambda` service also requires `$env:CLOUDFRONT_DOMAIN` and test-bucket-scoped AWS credentials.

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

#### What this test verifies

- ✅ Lambda function works correctly
- ✅ API Gateway event parsing
- ✅ All GDAL grid methods (min, max, idw, mean, count, stdev)
- ✅ Geospatial dependencies (PDAL, GDAL) are installed
- ✅ LIDAR data download and processing
- ✅ S3 integration and caching
- ✅ HTTP response formatting

#### What this test does NOT verify

- ❌ CloudFront/API Gateway integration
- ❌ Production deployment behavior
- ❌ Load testing or performance

This test verifies the Lambda function works in the exact same environment as AWS Lambda.

## Expected Output

The test runs multiple scenarios:

### 1. Normal tile requests (Statue of Liberty area)

Tests all six GDAL grid methods:

- **min**: Minimum elevation values
- **max**: Maximum elevation values
- **idw**: Inverse Distance Weighted interpolation
- **mean**: Average elevation values
- **count**: Number of points per cell
- **stdev**: Standard deviation of elevation values

Each method generates a unique tile file (e.g., `test_lambda_tile_min.jpg`, `test_lambda_tile_max.jpg`, etc.)

### 2. No data tile request (Null Island, outside US)

Tests the no-data redirect functionality for areas without LIDAR coverage.

#### Success indicators

- Status Code: 200 (for valid tiles) or 302 (for no data)
- Response is base64 encoded (tile data) or redirect (no data)
- Six unique tile files created with size > 0 bytes (one for each grid method)

## Direct Python Testing Architecture

```mermaid
flowchart TD
    subgraph Local["Local Development"]
        PythonTest[Python Test Script]
        CondaEnv[Conda Environment]
        LocalFiles[Local Tile Files]
    end

    subgraph AWS["AWS Services"]
        USGSS3[(USGS 3DEP S3)]
    end

    PythonTest -->|Uses| CondaEnv
    USGSS3 -->|Provides LIDAR Data| CondaEnv
    CondaEnv -->|Saves| LocalFiles
```

## Docker Testing Architecture

```mermaid
flowchart TD
    subgraph Local["Local Machine"]
        DockerContainer[Docker Container]
        RIE[Runtime Interface Emulator]
        LambdaHandler[Lambda Handler]
    end

    subgraph AWS["AWS Services"]
        USGSS3[(USGS 3DEP S3)]
        S3Cache[(S3 Tile Cache)]
    end

    DockerContainer -->|Runs| RIE
    RIE -->|Simulates| LambdaHandler
    USGSS3 -->|Provides LIDAR Data| LambdaHandler
    LambdaHandler -->|Saves| S3Cache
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
docker run -it --name lidar-tile-generator-debug -v "$env:USERPROFILE\.aws-lambda-rie:/aws-lambda" -p 9000:8080 --entrypoint /aws-lambda/aws-lambda-rie -e S3_BUCKET_NAME=$env:S3_BUCKET_NAME <env vars> lidar-tile-generator conda run --no-capture-output -n lidar python -m awslambdaric lidar_tile_generator.lambda_handler
```

### Docker Command Syntax

**IMPORTANT**: The `--entrypoint` flag must come BEFORE the image name:

```bash
# CORRECT:
docker run -d -v "$env:USERPROFILE\.aws-lambda-rie:/aws-lambda" -v "$env:USERPROFILE\.aws:/root/.aws" -p 9000:8080 --entrypoint /aws-lambda/aws-lambda-rie -e S3_BUCKET_NAME=$env:S3_BUCKET_NAME lidar-tile-generator conda run -n lidar python -m awslambdaric lidar_tile_generator.lambda_handler

# WRONG (will cause "executable file not found" error):
docker run -d -v "$env:USERPROFILE\.aws-lambda-rie:/aws-lambda" -p 9000:8080 -e S3_BUCKET_NAME=$env:S3_BUCKET_NAME lidar-tile-generator --entrypoint /aws-lambda/aws-lambda-rie "conda run -n lidar python -m awslambdaric lidar_tile_generator.lambda_handler"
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

#### If you see "Unable to locate credentials" errors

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

- `test_lambda_tile_min.jpg` - Generated test tile (minimum elevation)
- `test_lambda_tile_max.jpg` - Generated test tile (maximum elevation)
- `test_lambda_tile_idw.jpg` - Generated test tile (inverse distance weighted)
- `test_lambda_tile_mean.jpg` - Generated test tile (average elevation)
- `test_lambda_tile_count.jpg` - Generated test tile (point count)
- `test_lambda_tile_stdev.jpg` - Generated test tile (standard deviation)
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
