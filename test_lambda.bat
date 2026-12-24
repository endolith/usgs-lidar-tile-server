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
echo Step 1b: Checking S3_BUCKET_NAME...
rem Check before stopping any container or starting Lambda so the verifier and
rem container share one explicit test bucket and production is never defaulted.
if not defined S3_BUCKET_NAME (
    echo ERROR: Set S3_BUCKET_NAME to the dedicated test bucket before running this script.
    exit /b 1
)

echo.
echo Step 2: Stopping and removing any existing containers...
REM Stop and remove container by name to avoid conflicts
docker stop lidar-tile-generator-container 2>nul
docker rm lidar-tile-generator-container 2>nul

echo.
echo Step 3: Getting git commit hash for version...
REM Get the current git commit hash to use as version identifier
for /f "tokens=*" %%i in ('git rev-parse --short HEAD') do set GIT_COMMIT=%%i
echo Using git commit: %GIT_COMMIT%

echo.
echo Step 4: Building container...
REM --platform linux/amd64 required because mercantile/geopandas only support x86_64 (GDAL/PDAL support ARM64 but Python wrappers don't)
REM --provenance=false tells Docker not to add extra metadata that Lambda doesn't like
REM -t %IMAGE_TAG% tags the built image with its commit before resolving its immutable ID
REM --build-arg SERVER_VERSION=%GIT_COMMIT% passes the git commit hash as build argument
set IMAGE_TAG=lidar-tile-generator:%GIT_COMMIT%
docker build --platform linux/amd64 --provenance=false --build-arg SERVER_VERSION=%GIT_COMMIT% -t %IMAGE_TAG% .
if errorlevel 1 (
    echo ERROR: Docker build failed - refusing to launch a previous image.
    exit /b 1
)
rem Resolve the built tag to its immutable image ID and launch that exact ID.
set IMAGE_ID=
for /f "tokens=*" %%i in ('docker image inspect --format "{{.Id}}" %IMAGE_TAG%') do set IMAGE_ID=%%i
if not defined IMAGE_ID (
    echo ERROR: Could not resolve the built image ID for %IMAGE_TAG%.
    exit /b 1
)
echo Built immutable image ID: %IMAGE_ID%

echo.
echo Step 5: Starting Lambda container with RIE...
REM Start container in background and capture logs to a file
REM -d runs container in detached mode (background)
REM --name lidar-tile-generator-container assigns a specific name for easy reference
REM -v "%USERPROFILE%\.aws-lambda-rie:/aws-lambda" mounts the RIE executable into container
REM    Note: Using %USERPROFILE% (batch syntax) instead of $env:USERPROFILE (PowerShell syntax)
REM -p 9000:8080 maps host port 9000 to container port 8080 (RIE listens on 8080)
REM --entrypoint /aws-lambda/aws-lambda-rie overrides default entrypoint to use RIE
REM    IMPORTANT: --entrypoint must come BEFORE the image name
REM -e AWS_ACCESS_KEY_ID=... passes AWS credentials as environment variables
REM    Required because conda environment doesn't read mounted credential files properly
REM -e AWS_DEFAULT_REGION=us-east-2 sets the AWS region
REM -e CLOUDFRONT_DOMAIN=... sets CloudFront domain for no-data redirects
REM -e AWS_LAMBDA_FUNCTION_NAME=test ensures Lambda catalog initialization runs under local RIE
REM IMAGE_ID is the immutable image built in Step 4
REM -e S3_BUCKET_NAME=... passes the same test bucket the host verifier reads
REM conda run --no-capture-output -n lidar python -m awslambdaric lidar_tile_generator.lambda_handler
REM    --no-capture-output allows Python logs to flow through conda to Docker logs
REM    Runs Python in the conda environment with the Lambda handler
REM
REM IMPORTANT: Replace the AWS credentials and CloudFront domain with your actual values
REM You can also set these as environment variables and use %AWS_ACCESS_KEY_ID% etc.
docker run -d --name lidar-tile-generator-container -v "%USERPROFILE%\.aws-lambda-rie:/aws-lambda" -p 9000:8080 --entrypoint /aws-lambda/aws-lambda-rie -e AWS_ACCESS_KEY_ID=%AWS_ACCESS_KEY_ID% -e AWS_SECRET_ACCESS_KEY=%AWS_SECRET_ACCESS_KEY% -e AWS_DEFAULT_REGION=us-east-2 -e CLOUDFRONT_DOMAIN=%CLOUDFRONT_DOMAIN% -e AWS_LAMBDA_FUNCTION_NAME=test -e S3_BUCKET_NAME=%S3_BUCKET_NAME% %IMAGE_ID% conda run --no-capture-output -n lidar python -m awslambdaric lidar_tile_generator.lambda_handler
if errorlevel 1 (
    echo ERROR: Failed to start the Lambda container with the candidate image.
    exit /b 1
)
set RUNNING_IMAGE_ID=
for /f "tokens=*" %%i in ('docker inspect --format "{{.Image}}" lidar-tile-generator-container') do set RUNNING_IMAGE_ID=%%i
if not "%RUNNING_IMAGE_ID%"=="%IMAGE_ID%" (
    echo ERROR: Running container image %RUNNING_IMAGE_ID% does not match built image %IMAGE_ID%.
    exit /b 1
)
echo Verified running container uses image ID: %RUNNING_IMAGE_ID%

echo.
echo Step 6: Waiting for container to start...
REM timeout /t 5 /nobreak waits 5 seconds for container to fully initialize
REM /nobreak prevents user from skipping the wait with Ctrl+C
timeout /t 5 /nobreak >nul

echo.
echo Step 7: Testing Lambda function...
REM This runs our test script that sends API Gateway events to the Lambda function
set TEST_FAILED=0
python test_lambda_local.py
if errorlevel 1 (
    set TEST_FAILED=1
    echo.
    echo ERROR: Local Lambda verification failed - see output above.
)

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

echo.
if "%TEST_FAILED%"=="1" (
    echo ========================================
    echo Testing FAILED!
    echo ========================================
    exit /b 1
)
echo ========================================
echo Testing complete!
echo ========================================
echo.
echo To check logs again: docker logs lidar-tile-generator-container
echo To stop container: docker stop lidar-tile-generator-container
echo.
