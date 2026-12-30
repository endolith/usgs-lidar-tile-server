# Local Testing Guide

## Prerequisites

1. **Docker** - Docker Desktop or Docker Engine, installed from [docker.com](https://www.docker.com/products/docker-desktop/)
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

**Linux/macOS (Bash):**

```bash
# Set required environment variables
export SERVER_VERSION="local-test"
# S3_BUCKET_NAME must name a non-production test bucket
export S3_BUCKET_NAME="your-test-bucket"

# Test all grid methods
python test_multiple_methods.py
```

**Windows (PowerShell):**

```powershell
# Set required environment variables
$env:SERVER_VERSION = "local-test"
# S3_BUCKET_NAME must name a non-production test bucket
$env:S3_BUCKET_NAME = "your-test-bucket"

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

**Linux/macOS (Bash):**

```bash
mkdir -p "$HOME/.aws-lambda-rie"
curl -fsSL -o "$HOME/.aws-lambda-rie/aws-lambda-rie" https://github.com/aws/aws-lambda-runtime-interface-emulator/releases/latest/download/aws-lambda-rie
chmod +x "$HOME/.aws-lambda-rie/aws-lambda-rie"
```

**Windows (PowerShell):**

```powershell
New-Item -ItemType Directory -Force -Path "$env:USERPROFILE\.aws-lambda-rie" | Out-Null
Invoke-WebRequest -OutFile "$env:USERPROFILE\.aws-lambda-rie\aws-lambda-rie" https://github.com/aws/aws-lambda-runtime-interface-emulator/releases/latest/download/aws-lambda-rie
```

#### Step 2: Build the container

**Linux/macOS (Bash):**

```bash
if ! SERVER_VERSION="$(git rev-parse --short HEAD)"; then
  echo "git rev-parse failed" >&2
  exit 1
fi
if ! GIT_STATUS="$(git status --porcelain)"; then
  echo "git status failed" >&2
  exit 1
fi
if [ -n "$GIT_STATUS" ]; then SERVER_VERSION="${SERVER_VERSION}-dirty"; fi
docker build --platform linux/amd64 --provenance=false --build-arg SERVER_VERSION="$SERVER_VERSION" -t lidar-tile-generator .
```

**Windows (PowerShell):**

```powershell
& {
  $SERVER_VERSION = git rev-parse --short HEAD
  if ($LASTEXITCODE -ne 0) { throw "git rev-parse failed" }
  $GIT_STATUS = git status --porcelain
  if ($LASTEXITCODE -ne 0) { throw "git status failed" }
  if ($GIT_STATUS) { $SERVER_VERSION = "$SERVER_VERSION-dirty" }
  docker build --platform linux/amd64 --provenance=false --build-arg "SERVER_VERSION=$SERVER_VERSION" -t lidar-tile-generator .
}
```

`SERVER_VERSION` appends `-dirty` when the working tree has uncommitted changes, so locally edited development images are not labeled as a clean commit. Build release images from a clean working tree.

If the build fails, stop before running the container or tests; otherwise the old `lidar-tile-generator:latest` image would be tested instead of the current code. The development-workflow rebuild step below has the same requirement.

#### Step 3: Run with RIE (IMPORTANT: --entrypoint must come BEFORE image name)

**CRITICAL: Pass AWS credentials as environment variables (required for conda environment)**

**Linux/macOS (Bash):**

```bash
# Set these in the host shell before running docker.
export AWS_ACCESS_KEY_ID="your_access_key_id"
export AWS_SECRET_ACCESS_KEY="your_secret_access_key"
# Long-term keys: clear any session token left over from an earlier session.
unset AWS_SESSION_TOKEN
# Temporary credentials: uncomment the next line. It must follow the unset line.
# export AWS_SESSION_TOKEN="your_session_token"
export AWS_DEFAULT_REGION="us-east-2"
export CLOUDFRONT_DOMAIN="your-cloudfront-domain.cloudfront.net"
# Use a separate test bucket; do not point local tests at the production bucket.
export S3_BUCKET_NAME="your-test-bucket"

docker rm -f lidar-tile-generator-container 2>/dev/null || true
docker run -d --name lidar-tile-generator-container -v "$HOME/.aws-lambda-rie:/aws-lambda" -p 9000:8080 --entrypoint /aws-lambda/aws-lambda-rie -e AWS_ACCESS_KEY_ID -e AWS_SECRET_ACCESS_KEY -e AWS_SESSION_TOKEN -e AWS_DEFAULT_REGION -e CLOUDFRONT_DOMAIN -e S3_BUCKET_NAME lidar-tile-generator conda run -n lidar python -m awslambdaric lidar_tile_generator.lambda_handler
```

**Windows (PowerShell):**

```powershell
# Set these in the host shell before running docker.
$env:AWS_ACCESS_KEY_ID = "your_access_key_id"
$env:AWS_SECRET_ACCESS_KEY = "your_secret_access_key"
# Long-term keys: clear any session token left over from an earlier session.
Remove-Item Env:AWS_SESSION_TOKEN -ErrorAction SilentlyContinue
# Temporary credentials: uncomment the next line. It must follow the Remove-Item line.
# $env:AWS_SESSION_TOKEN = "your_session_token"
$env:AWS_DEFAULT_REGION = "us-east-2"
$env:CLOUDFRONT_DOMAIN = "your-cloudfront-domain.cloudfront.net"
# Use a separate test bucket; do not point local tests at the production bucket.
$env:S3_BUCKET_NAME = "your-test-bucket"

docker rm -f lidar-tile-generator-container 2>$null
docker run -d --name lidar-tile-generator-container -v "$env:USERPROFILE\.aws-lambda-rie:/aws-lambda" -p 9000:8080 --entrypoint /aws-lambda/aws-lambda-rie -e AWS_ACCESS_KEY_ID -e AWS_SECRET_ACCESS_KEY -e AWS_SESSION_TOKEN -e AWS_DEFAULT_REGION -e CLOUDFRONT_DOMAIN -e S3_BUCKET_NAME lidar-tile-generator conda run -n lidar python -m awslambdaric lidar_tile_generator.lambda_handler
```

**Note**:

- Replace the placeholder values with your actual values
- `AWS_SESSION_TOKEN` is needed only when using temporary credentials; clearing it first prevents a stale token from breaking long-term keys
- `S3_BUCKET_NAME` must be a separate test bucket, not `endolith-usgs-lidar-tiles`, with credentials that cannot write to the production bucket; local tests write generated tiles there. The container command forwards the same `S3_BUCKET_NAME` value that `test_lambda_local.py` checks; `test_lambda_local.py` refuses a missing or production bucket and inspects the container publishing TCP port 9000 on `localhost` so it fails when the container uses a different bucket or publishes the port only on another host address. It invokes the Lambda inside that verified container with `docker exec`, rather than through the host port. The handler also refuses to start if `S3_BUCKET_NAME` is missing.
- The conda environment requires environment variables for AWS credentials (file mounting and AWS_PROFILE don't work)
- The Lambda function requires AWS credentials to access S3 for tile caching
- On Windows, `.\test_lambda.bat` runs the build, container replacement, test, and log display using the `lidar` conda environment; it verifies `S3_BUCKET_NAME` and reads Git metadata before stopping an existing container, forwards the long-term AWS credentials, `CLOUDFRONT_DOMAIN`, and `S3_BUCKET_NAME` by name so their values are not expanded into Docker's process arguments, forwards `AWS_SESSION_TOKEN` when set (and clears a stale token when unset), binds the RIE port to `127.0.0.1:9000` so temporary credentials are not reachable from other hosts, and stops with a nonzero exit status if the Git metadata lookup, build, container start, or smoke test fails

#### Step 4: Test the Lambda function

```bash
python test_lambda_local.py
```

This tests the **exact same Lambda function** that will run on AWS, using the Runtime Interface Emulator.

**Note**: Pass AWS credentials as environment variables for S3 access (see Step 3). The function will generate tiles and save them to S3 for caching. `test_lambda_local.py` refuses to run unless `S3_BUCKET_NAME` is set to a separate test bucket, and it inspects the container publishing TCP port 9000 on `localhost` to confirm it uses that same bucket. It then invokes the Lambda inside that verified container with `docker exec`, so replacing the container cannot redirect requests to an unverified one.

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

**Linux/macOS (Bash):**

```bash
export S3_BUCKET_NAME="your-test-bucket"

# Get an interactive shell in the same container
docker-compose run shell

# Inside the container, you can:
python -c "from lidar_tile_generator import lambda_handler; print('Lambda handler imported successfully')"
```

On Windows (PowerShell), set `$env:S3_BUCKET_NAME = "your-test-bucket"` and run `docker-compose run shell` from the repository root; the commands inside the container are the same.

## What the Test Does

The local test will:

1. **Start Lambda container** - Runs the exact same container that will be deployed to AWS
2. **Use Runtime Interface Emulator** - Simulates AWS Lambda environment locally
3. **Test Lambda handler** - Calls the actual `lambda_handler` function with API Gateway events
4. **Generate tiles** - Creates sample tiles using multiple grid methods
5. **Save test images** - Creates `test_lambda_tile.jpg` files you can view
6. **Save to S3** - Caches tiles in the configured test bucket for future requests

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

The supplied `test_lambda.bat` Windows helper shows the full container logs after testing, including when the tests fail, so you can review timing and diagnostic information.

If you want real-time streaming logs instead, start the container interactively. Set the AWS/CloudFront and `S3_BUCKET_NAME` environment variables from Step 3 in your shell first; the bare `-e` flags forward them to the container:

**Linux/macOS (Bash):**

```bash
docker run -it --name lidar-tile-generator-debug -v "$HOME/.aws-lambda-rie:/aws-lambda" -p 9000:8080 --entrypoint /aws-lambda/aws-lambda-rie -e AWS_ACCESS_KEY_ID -e AWS_SECRET_ACCESS_KEY -e AWS_SESSION_TOKEN -e AWS_DEFAULT_REGION -e CLOUDFRONT_DOMAIN -e S3_BUCKET_NAME lidar-tile-generator conda run --no-capture-output -n lidar python -m awslambdaric lidar_tile_generator.lambda_handler
```

**Windows (PowerShell):**

```powershell
docker run -it --name lidar-tile-generator-debug -v "$env:USERPROFILE\.aws-lambda-rie:/aws-lambda" -p 9000:8080 --entrypoint /aws-lambda/aws-lambda-rie -e AWS_ACCESS_KEY_ID -e AWS_SECRET_ACCESS_KEY -e AWS_SESSION_TOKEN -e AWS_DEFAULT_REGION -e CLOUDFRONT_DOMAIN -e S3_BUCKET_NAME lidar-tile-generator conda run --no-capture-output -n lidar python -m awslambdaric lidar_tile_generator.lambda_handler
```

### Docker Command Syntax

**IMPORTANT**: The `--entrypoint` flag must come BEFORE the image name:

**Linux/macOS (Bash):**

```bash
# CORRECT (after setting the AWS/CloudFront and S3_BUCKET_NAME variables from Step 3):
docker run -d --name lidar-tile-generator-container -v "$HOME/.aws-lambda-rie:/aws-lambda" -p 9000:8080 --entrypoint /aws-lambda/aws-lambda-rie -e AWS_ACCESS_KEY_ID -e AWS_SECRET_ACCESS_KEY -e AWS_SESSION_TOKEN -e AWS_DEFAULT_REGION -e CLOUDFRONT_DOMAIN -e S3_BUCKET_NAME lidar-tile-generator conda run -n lidar python -m awslambdaric lidar_tile_generator.lambda_handler

# WRONG (will cause "executable file not found" error):
docker run -d -v "$HOME/.aws-lambda-rie:/aws-lambda" -p 9000:8080 lidar-tile-generator --entrypoint /aws-lambda/aws-lambda-rie "conda run -n lidar python -m awslambdaric lidar_tile_generator.lambda_handler"
```

**Windows (PowerShell):**

```powershell
# CORRECT (after setting the AWS/CloudFront and S3_BUCKET_NAME variables from Step 3):
docker run -d --name lidar-tile-generator-container -v "$env:USERPROFILE\.aws-lambda-rie:/aws-lambda" -p 9000:8080 --entrypoint /aws-lambda/aws-lambda-rie -e AWS_ACCESS_KEY_ID -e AWS_SECRET_ACCESS_KEY -e AWS_SESSION_TOKEN -e AWS_DEFAULT_REGION -e CLOUDFRONT_DOMAIN -e S3_BUCKET_NAME lidar-tile-generator conda run -n lidar python -m awslambdaric lidar_tile_generator.lambda_handler

# WRONG (will cause "executable file not found" error):
docker run -d -v "$env:USERPROFILE\.aws-lambda-rie:/aws-lambda" -p 9000:8080 -e S3_BUCKET_NAME=$env:S3_BUCKET_NAME lidar-tile-generator --entrypoint /aws-lambda/aws-lambda-rie "conda run -n lidar python -m awslambdaric lidar_tile_generator.lambda_handler"
```

### AWS Credentials

For local testing, pass AWS credentials as environment variables (see Step 3). Set them in the host shell before starting the container:

**Linux/macOS (Bash):**

```bash
export AWS_ACCESS_KEY_ID="your_access_key_id"
export AWS_SECRET_ACCESS_KEY="your_secret_access_key"
# Long-term keys: clear any session token left over from an earlier session.
unset AWS_SESSION_TOKEN
# Temporary credentials: uncomment the next line. It must follow the unset line.
# export AWS_SESSION_TOKEN="your_session_token"
export AWS_DEFAULT_REGION="us-east-2"
export CLOUDFRONT_DOMAIN="your-cloudfront-domain.cloudfront.net"
export S3_BUCKET_NAME="your-test-bucket"
```

**Windows (PowerShell):**

```powershell
$env:AWS_ACCESS_KEY_ID = "your_access_key_id"
$env:AWS_SECRET_ACCESS_KEY = "your_secret_access_key"
# Long-term keys: clear any session token left over from an earlier session.
Remove-Item Env:AWS_SESSION_TOKEN -ErrorAction SilentlyContinue
# Temporary credentials: uncomment the next line. It must follow the Remove-Item line.
# $env:AWS_SESSION_TOKEN = "your_session_token"
$env:AWS_DEFAULT_REGION = "us-east-2"
$env:CLOUDFRONT_DOMAIN = "your-cloudfront-domain.cloudfront.net"
$env:S3_BUCKET_NAME = "your-test-bucket"
```

Use a separate test bucket for `S3_BUCKET_NAME` and credentials that cannot write to the production bucket. The `docker run` command passes them into the container with `-e`. This lets the Lambda function:

- Access S3 for tile caching
- Generate and save tiles successfully
- Test the complete workflow locally

#### If you see "Unable to locate credentials" errors

- Make sure AWS CLI is configured: `aws configure list`
- **SOLUTION**: Pass credentials as environment variables as shown above and in Step 3. File mounting (`-v "$HOME/.aws:/root/.aws"` on Linux/macOS or `-v "$env:USERPROFILE\.aws:/root/.aws"` on Windows) and `AWS_PROFILE` do not work in this conda-based container.
- The Lambda function requires AWS credentials to access S3 for tile caching

#### If `test_lambda_local.py` rejects `S3_BUCKET_NAME`

- Set `S3_BUCKET_NAME` to a separate test bucket and make sure it is set in the shell before starting the container and running the test script
- Do not use `endolith-usgs-lidar-tiles`; local tests write generated tiles to this bucket
- The script inspects the container publishing TCP port 9000 on `localhost` and rejects one whose `S3_BUCKET_NAME` is missing or differs from the shell's value, or whose port is bound only to another host address; remove and restart it with the same `S3_BUCKET_NAME` and `-p 9000:8080` using the Step 3 `docker run` command before retrying

### PDAL Warnings

You may see warnings like:

```
(PDAL Error) Can't load library libpdal_plugin_reader_draco.so
```

**These warnings are harmless** - draco is an optional compression plugin that PDAL can use but isn't required for our tile generation.

### Import Issues

If you get import errors:

```bash
# Run from the repository root
cd path/to/usgs-lidar-tile-server

# Try the interactive shell for debugging
docker-compose run shell
```

## Development Workflow

1. **Test Lambda function**: Run the docker run command above + `python test_lambda_local.py`
2. **Edit code**: Modify `lidar_tile_generator.py`
3. **Rebuild**:

   **Linux/macOS (Bash):**

   ```bash
   if ! SERVER_VERSION="$(git rev-parse --short HEAD)"; then
     echo "git rev-parse failed" >&2
     exit 1
   fi
   if ! GIT_STATUS="$(git status --porcelain)"; then
     echo "git status failed" >&2
     exit 1
   fi
   if [ -n "$GIT_STATUS" ]; then SERVER_VERSION="${SERVER_VERSION}-dirty"; fi
   docker build --platform linux/amd64 --provenance=false --build-arg SERVER_VERSION="$SERVER_VERSION" -t lidar-tile-generator .
   ```

   **Windows (PowerShell):**

   ```powershell
   & {
     $SERVER_VERSION = git rev-parse --short HEAD
     if ($LASTEXITCODE -ne 0) { throw "git rev-parse failed" }
     $GIT_STATUS = git status --porcelain
     if ($LASTEXITCODE -ne 0) { throw "git status failed" }
     if ($GIT_STATUS) { $SERVER_VERSION = "$SERVER_VERSION-dirty" }
     docker build --platform linux/amd64 --provenance=false --build-arg "SERVER_VERSION=$SERVER_VERSION" -t lidar-tile-generator .
   }
   ```

   On Windows, `.\test_lambda.bat` builds the image using the same short-commit-plus-`-dirty` value, replaces the old container, and runs the local test in one step when the environment variables from Step 3 are set. It stops with a nonzero exit status if the Git metadata lookup, build, or container start fails; if the smoke test fails, it displays the container logs and exits with the test's nonzero status. Commit changes and rebuild from a clean tree for release or verification.
4. **Test again**: Run the `docker rm` and `docker run` commands from the RIE step above so the rebuilt image replaces the old container on port 9000, then run `python test_lambda_local.py` (or rerun `.\test_lambda.bat` on Windows)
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
