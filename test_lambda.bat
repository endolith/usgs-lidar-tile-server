@echo off
echo ========================================
echo LIDAR Tile Server - Local Testing
echo ========================================
REM Container name: lidar-tile-generator-container (used for stop/logs commands)

echo.
echo Step 1: Waiting for Docker Desktop to be ready...
REM Wait for Docker to be available by checking if docker info command succeeds
REM This ensures Docker Desktop is fully started before proceeding
:wait_for_docker
docker info >nul 2>&1
if errorlevel 1 (
    echo Docker Desktop is not ready yet. Waiting 5 seconds...
    timeout /t 5 /nobreak >nul
    goto wait_for_docker
)
echo Docker Desktop is ready!

echo.
echo Step 1b: Checking S3_BUCKET_NAME points at a test bucket...
REM Match the handler's Python .strip() normalization before checking or forwarding.
set "NORMALIZED_S3_BUCKET="
for /f "delims=" %%i in ('python -c "import os; print(os.environ.get('S3_BUCKET_NAME', '').strip())"') do set "NORMALIZED_S3_BUCKET=%%i"
if errorlevel 1 (
    echo ERROR: Could not normalize S3_BUCKET_NAME with Python. Activate the lidar conda environment and retry.
    exit /b 1
)
set "S3_BUCKET_NAME=%NORMALIZED_S3_BUCKET%"
REM Never run smoke tests against the production bucket
if "%S3_BUCKET_NAME%"=="" (
    echo ERROR: S3_BUCKET_NAME is not set. Set it to a non-production test bucket and use credentials scoped to that bucket.
    exit /b 1
)
if /i "%S3_BUCKET_NAME%"=="endolith-usgs-lidar-tiles" (
    echo ERROR: S3_BUCKET_NAME points at the production bucket. Set it to a non-production test bucket.
    exit /b 1
)

echo.
echo Step 2: Getting git commit hash for version...
REM Record the short commit, plus a -dirty suffix for uncommitted changes, so tile
REM metadata matches the source that actually went into the image. Run this before
REM removing any existing container so a Git failure leaves it running.
set "SERVER_VERSION="
git rev-parse --short HEAD >nul 2>&1
if errorlevel 1 (
    echo ERROR: git rev-parse --short HEAD failed. Run this helper from a Git checkout with at least one commit.
    exit /b 1
)
for /f "tokens=*" %%i in ('git rev-parse --short HEAD') do set "SERVER_VERSION=%%i"
if not defined SERVER_VERSION (
    echo ERROR: git rev-parse --short HEAD returned no commit hash.
    exit /b 1
)
set "GIT_STATUS_FILE=%TEMP%\lidar-git-status-%RANDOM%.tmp"
git status --porcelain >"%GIT_STATUS_FILE%" 2>nul
if errorlevel 1 (
    del "%GIT_STATUS_FILE%" >nul 2>&1
    echo ERROR: git status --porcelain failed. Cannot determine whether the checkout is clean.
    exit /b 1
)
set "GIT_DIRTY="
for /f "usebackq tokens=*" %%i in ("%GIT_STATUS_FILE%") do set "GIT_DIRTY=1"
del "%GIT_STATUS_FILE%" >nul 2>&1
if defined GIT_DIRTY set "SERVER_VERSION=%SERVER_VERSION%-dirty"
echo Using SERVER_VERSION: %SERVER_VERSION%

echo.
echo Step 3: Stopping and removing any existing containers...
REM Stop and remove container by name to avoid conflicts
docker stop lidar-tile-generator-container 2>nul
docker rm lidar-tile-generator-container 2>nul

echo.
echo Step 4: Building container...
REM --platform linux/amd64 required because mercantile/geopandas only support x86_64 (GDAL/PDAL support ARM64 but Python wrappers don't)
REM --provenance=false tells Docker not to add extra metadata that Lambda doesn't like
REM -t lidar-tile-generator tags the image with our name
REM --build-arg SERVER_VERSION passes the commit (and -dirty suffix) as build argument
docker build --platform linux/amd64 --provenance=false --build-arg SERVER_VERSION=%SERVER_VERSION% -t lidar-tile-generator .
if errorlevel 1 (
    echo ERROR: Docker build failed. See the build output above.
    exit /b 1
)

echo.
echo Step 5: Starting Lambda container with RIE...
REM Start container in background and capture logs to a file
REM -d runs container in detached mode (background)
REM --name lidar-tile-generator-container assigns a specific name for easy reference
REM -v "%USERPROFILE%\.aws-lambda-rie:/aws-lambda" mounts the RIE executable into container
REM    Note: Using %USERPROFILE% (batch syntax) instead of $env:USERPROFILE (PowerShell syntax)
REM -p 127.0.0.1:9000:8080 maps host loopback port 9000 to container port 8080 (RIE listens on 8080)
REM    Binding to loopback keeps temporary AWS credentials from being reachable on other hosts
REM --entrypoint /aws-lambda/aws-lambda-rie overrides default entrypoint to use RIE
REM    IMPORTANT: --entrypoint must come BEFORE the image name
REM -e AWS_ACCESS_KEY_ID (without a value) forwards the credential from this shell
REM    without putting its value in Docker's process arguments
REM    Required because conda environment doesn't read mounted credential files properly
REM -e AWS_SESSION_TOKEN forwards temporary credentials when set; when unset we pass
REM    an explicit empty value so a stale host token cannot leak into the container
REM -e AWS_DEFAULT_REGION=us-east-2 sets the AWS region
REM -e CLOUDFRONT_DOMAIN forwards the domain for no-data redirects from this shell
REM -e S3_BUCKET_NAME forwards the isolated test bucket from this shell
REM lidar-tile-generator is our image name
REM conda run --no-capture-output -n lidar python -m awslambdaric lidar_tile_generator.lambda_handler
REM    --no-capture-output allows Python logs to flow through conda to Docker logs
REM    Runs Python in the conda environment with the Lambda handler
REM
REM Set the environment variables from Step 3; forwarding them by name keeps
REM credentials out of the docker run process arguments.
set "AWS_SESSION_TOKEN_ARGS=-e AWS_SESSION_TOKEN="
if defined AWS_SESSION_TOKEN set "AWS_SESSION_TOKEN_ARGS=-e AWS_SESSION_TOKEN"
docker run -d --name lidar-tile-generator-container -v "%USERPROFILE%\.aws-lambda-rie:/aws-lambda" -p 127.0.0.1:9000:8080 --entrypoint /aws-lambda/aws-lambda-rie -e AWS_ACCESS_KEY_ID -e AWS_SECRET_ACCESS_KEY %AWS_SESSION_TOKEN_ARGS% -e AWS_DEFAULT_REGION=us-east-2 -e CLOUDFRONT_DOMAIN -e S3_BUCKET_NAME lidar-tile-generator conda run --no-capture-output -n lidar python -m awslambdaric lidar_tile_generator.lambda_handler
if errorlevel 1 (
    echo ERROR: Failed to start the Lambda container. See the Docker output above.
    exit /b 1
)

echo.
echo Step 6: Waiting for container to start...
REM timeout /t 5 /nobreak waits 5 seconds for container to fully initialize
REM /nobreak prevents user from skipping the wait with Ctrl+C
timeout /t 5 /nobreak >nul

echo.
echo Step 7: Testing Lambda function...
REM This runs our test script that sends API Gateway events to the Lambda function
python test_lambda_local.py
set "TEST_EXIT=%ERRORLEVEL%"

echo.
echo Step 8: Showing container logs...
REM Show full container logs for complete timing information
echo.
echo ====================================================================
echo NOTE: You may see PDAL warnings about 'draco' plugin not found.
echo These warnings are harmless - draco is an optional compression
echo plugin that PDAL can use but isn't required for our tile generation.
echo ====================================================================
echo.
docker logs lidar-tile-generator-container
if not "%TEST_EXIT%"=="0" (
    echo ERROR: Lambda smoke tests failed with exit code %TEST_EXIT%.
    exit /b %TEST_EXIT%
)

echo.
echo ========================================
echo Testing complete!
echo ========================================
echo.
echo To check logs again: docker logs lidar-tile-generator-container
echo To stop container: docker stop lidar-tile-generator-container
echo.
