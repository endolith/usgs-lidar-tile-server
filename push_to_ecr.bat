@echo off
setlocal EnableExtensions
echo ========================================
echo LIDAR Tile Server - Push to ECR
echo ========================================

echo.
echo Step 1: Getting git commit hash for version...
REM Get the current git commit hash to use as version identifier
REM Clear any inherited value so a failed Git lookup cannot reuse it.
set "GIT_COMMIT="
for /f "tokens=*" %%i in ('git rev-parse --short HEAD') do set GIT_COMMIT=%%i
if not defined GIT_COMMIT (
    echo Could not determine git commit hash; no image was pushed.
    exit /b 1
)
echo Using git commit: %GIT_COMMIT%

echo.
echo Step 2: Building Docker image...
REM --platform linux/amd64 required because mercantile/geopandas only support x86_64 (GDAL/PDAL support ARM64 but Python wrappers don't)
REM --provenance=false tells Docker not to add extra metadata that Lambda doesn't like
REM Tag the build with its commit so the push step cannot fall back to an older local image.
REM --build-arg SERVER_VERSION=%GIT_COMMIT% passes the git commit hash as build argument
docker build --platform linux/amd64 --provenance=false --build-arg SERVER_VERSION=%GIT_COMMIT% -t lidar-tile-generator:%GIT_COMMIT% .
if errorlevel 1 (
    echo Docker build failed; no image was pushed.
    exit /b 1
)

echo.
echo Step 3: Logging into ECR...
REM aws ecr get-login-password gets a temporary password for Docker login
REM --region us-east-2 specifies the AWS region where our ECR repository is located
REM | docker login --username AWS --password-stdin pipes the password to Docker login
REM 123456789012.dkr.ecr.us-east-2.amazonaws.com is our ECR registry URL
aws ecr get-login-password --region us-east-2 | docker login --username AWS --password-stdin 123456789012.dkr.ecr.us-east-2.amazonaws.com
if errorlevel 1 (
    echo ECR login failed; no image was pushed.
    exit /b 1
)

echo.
echo Step 4: Tagging the built image for ECR...
REM docker tag creates a new tag pointing to the same image
REM lidar-tile-generator:%GIT_COMMIT% is the image produced by the successful build above
REM 123456789012.dkr.ecr.us-east-2.amazonaws.com/lidar-tile-generator:latest is the ECR repository URL with tag
docker tag lidar-tile-generator:%GIT_COMMIT% 123456789012.dkr.ecr.us-east-2.amazonaws.com/lidar-tile-generator:latest
if errorlevel 1 (
    echo Docker tag failed; no image was pushed.
    exit /b 1
)

echo.
echo Step 5: Pushing to ECR...
REM docker push uploads the tagged image to ECR
REM This may take several minutes depending on image size and internet speed
docker push 123456789012.dkr.ecr.us-east-2.amazonaws.com/lidar-tile-generator:latest
if errorlevel 1 (
    echo Docker push failed.
    exit /b 1
)

echo.
echo ========================================
echo Push complete!
echo ========================================
echo.
echo Next steps:
echo 1. Update your Lambda function to use the new image
echo 2. Test the deployment with: test_lambda.bat
echo.
