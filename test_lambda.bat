@echo off
echo ========================================
echo LIDAR Tile Server - Local Testing
echo ========================================
REM Container name: lidar-tile-generator-container (used for stop/logs commands)

echo.
echo Step 1: Checking local test bucket...
REM Local runs write generated tiles and cache entries to S3; refuse the default production bucket
REM before waiting on, stopping, or building containers.
if not defined S3_BUCKET_NAME (
    echo ERROR: Set S3_BUCKET_NAME to a separate test bucket before running local tests.
    exit /b 1
)
if /i "%S3_BUCKET_NAME%"=="endolith-usgs-lidar-tiles" (
    echo ERROR: S3_BUCKET_NAME must not be the production bucket endolith-usgs-lidar-tiles.
    exit /b 1
)

echo.
echo Step 2: Waiting for Docker Desktop to be ready...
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
echo Step 3: Stopping and removing any existing containers...
REM Stop and remove container by name to avoid conflicts
docker stop lidar-tile-generator-container 2>nul
docker rm lidar-tile-generator-container 2>nul

echo.
echo Step 4: Getting git commit hash for version...
REM Get the current git commit hash to use as version identifier.
REM Write command output to temp files so failures can be checked: a for /f
REM body runs in a subprocess and resets ERRORLEVEL.
set "GIT_COMMIT_FILE=%TEMP%\lidar_git_commit_%RANDOM%.tmp"
git rev-parse --short HEAD > "%GIT_COMMIT_FILE%"
if errorlevel 1 (
    del "%GIT_COMMIT_FILE%" 2>nul
    echo ERROR: git rev-parse failed. Cannot determine the server version.
    exit /b 1
)
set /p GIT_COMMIT=<"%GIT_COMMIT_FILE%"
del "%GIT_COMMIT_FILE%" 2>nul
if not defined GIT_COMMIT (
    echo ERROR: git rev-parse returned an empty commit hash.
    exit /b 1
)
REM Local helper labels trees with uncommitted changes so builds are not mistaken for clean commits
set "GIT_STATUS_FILE=%TEMP%\lidar_git_status_%RANDOM%.tmp"
git status --porcelain > "%GIT_STATUS_FILE%"
if errorlevel 1 (
    del "%GIT_STATUS_FILE%" 2>nul
    echo ERROR: git status failed. Refusing to label the build.
    exit /b 1
)
set DIRTY=
for /f "usebackq delims=" %%i in ("%GIT_STATUS_FILE%") do set DIRTY=1
del "%GIT_STATUS_FILE%" 2>nul
if defined DIRTY set GIT_COMMIT=%GIT_COMMIT%-dirty
echo Using git commit: %GIT_COMMIT%

echo.
echo Step 5: Building container...
REM --platform linux/amd64 required because mercantile/geopandas only support x86_64 (GDAL/PDAL support ARM64 but Python wrappers don't)
REM --provenance=false tells Docker not to add extra metadata that Lambda doesn't like
REM -t lidar-tile-generator tags the image with our name
REM --build-arg SERVER_VERSION=%GIT_COMMIT% passes the git commit hash as build argument
docker build --platform linux/amd64 --provenance=false --build-arg SERVER_VERSION=%GIT_COMMIT% -t lidar-tile-generator .
if errorlevel 1 (
    echo ERROR: docker build failed.
    exit /b 1
)

echo.
echo Step 6: Starting Lambda container with RIE...
REM Start container in background and capture logs to a file
REM -d runs container in detached mode (background)
REM --name lidar-tile-generator-container assigns a specific name for easy reference
REM -v "%USERPROFILE%\.aws-lambda-rie:/aws-lambda" mounts the RIE executable into container
REM    Note: Using %USERPROFILE% (batch syntax) instead of $env:USERPROFILE (PowerShell syntax)
REM -p 9000:8080 maps host port 9000 to container port 8080 (RIE listens on 8080)
REM --entrypoint /aws-lambda/aws-lambda-rie overrides default entrypoint to use RIE
REM    IMPORTANT: --entrypoint must come BEFORE the image name
REM -e AWS_ACCESS_KEY_ID=... passes AWS credentials as environment variables
REM -e AWS_SESSION_TOKEN forwards the token when temporary credentials are in use
REM    Required because conda environment doesn't read mounted credential files properly
REM -e AWS_DEFAULT_REGION=us-east-2 sets the AWS region
REM -e CLOUDFRONT_DOMAIN=... sets CloudFront domain for no-data redirects
REM -e S3_BUCKET_NAME forwards the separate test bucket used for tile caching
REM lidar-tile-generator is our image name
REM conda run --no-capture-output -n lidar python -m awslambdaric lidar_tile_generator.lambda_handler
REM    --no-capture-output allows Python logs to flow through conda to Docker logs
REM    Runs Python in the conda environment with the Lambda handler
REM
REM IMPORTANT: Replace the AWS credentials and CloudFront domain with your actual values
REM You can also set these as environment variables and use %AWS_ACCESS_KEY_ID% etc.
docker run -d --name lidar-tile-generator-container -v "%USERPROFILE%\.aws-lambda-rie:/aws-lambda" -p 9000:8080 --entrypoint /aws-lambda/aws-lambda-rie -e AWS_ACCESS_KEY_ID=%AWS_ACCESS_KEY_ID% -e AWS_SECRET_ACCESS_KEY=%AWS_SECRET_ACCESS_KEY% -e AWS_SESSION_TOKEN -e AWS_DEFAULT_REGION=us-east-2 -e CLOUDFRONT_DOMAIN=%CLOUDFRONT_DOMAIN% -e S3_BUCKET_NAME=%S3_BUCKET_NAME% lidar-tile-generator conda run --no-capture-output -n lidar python -m awslambdaric lidar_tile_generator.lambda_handler
if errorlevel 1 (
    echo ERROR: docker run failed. The replacement container did not start.
    exit /b 1
)

echo.
echo Step 7: Waiting for container to start...
REM timeout /t 5 /nobreak waits 5 seconds for container to fully initialize
REM /nobreak prevents user from skipping the wait with Ctrl+C
timeout /t 5 /nobreak >nul

echo.
echo Step 8: Testing Lambda function...
REM This runs our test script that sends API Gateway events to the Lambda function
set TEST_FAILED=
python test_lambda_local.py
if errorlevel 1 set TEST_FAILED=1

echo.
echo Step 9: Showing container logs...
REM Show full container logs for complete timing information
echo.
echo ====================================================================
echo NOTE: You may see PDAL warnings about 'draco' plugin not found.
echo These warnings are harmless - draco is an optional compression
echo plugin that PDAL can use but isn't required for our tile generation.
echo ====================================================================
echo.
docker logs lidar-tile-generator-container

if defined TEST_FAILED (
    echo.
    echo ERROR: One or more Lambda test events failed.
    exit /b 1
)

echo.
echo ========================================
echo Testing complete!
echo ========================================
echo.
echo To check logs again: docker logs lidar-tile-generator-container
echo To stop container: docker stop lidar-tile-generator-container
echo.
