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

REM Generate a unique run id so concurrent builds at the same commit use distinct tags.
set "RUN_ID="
for /f "delims=" %%i in ('powershell -NoProfile -Command "[guid]::NewGuid().ToString('N')"') do set RUN_ID=%%i
if not defined RUN_ID (
    echo Could not generate a unique build id; no image was pushed.
    exit /b 1
)
set "IMAGE_TAG=%GIT_COMMIT%-%RUN_ID%"
echo Using image tag: %IMAGE_TAG%

echo.
echo Step 2: Building Docker image...
REM --platform linux/amd64 required because mercantile/geopandas only support x86_64 (GDAL/PDAL support ARM64 but Python wrappers don't)
REM --provenance=false tells Docker not to add extra metadata that Lambda doesn't like
REM Tag the build with its commit and run id so concurrent runs cannot reuse each other's local image.
REM --build-arg SERVER_VERSION=%GIT_COMMIT% passes the git commit hash as build argument
docker build --platform linux/amd64 --provenance=false --build-arg SERVER_VERSION=%GIT_COMMIT% -t lidar-tile-generator:%IMAGE_TAG% .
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
echo Step 4: Tagging and pushing the run-specific image to ECR...
REM docker tag creates a new ECR tag pointing to the same image
REM lidar-tile-generator:%IMAGE_TAG% is the image produced by the successful build above
REM Keep the ECR tag unique to this run so concurrent same-commit runs cannot overwrite each other
docker tag lidar-tile-generator:%IMAGE_TAG% 123456789012.dkr.ecr.us-east-2.amazonaws.com/lidar-tile-generator:%IMAGE_TAG%
if errorlevel 1 (
    echo Docker tag failed; no image was pushed.
    exit /b 1
)
REM docker push uploads the run-specific image to ECR
REM This may take several minutes depending on image size and internet speed
docker push 123456789012.dkr.ecr.us-east-2.amazonaws.com/lidar-tile-generator:%IMAGE_TAG%
if errorlevel 1 (
    echo Docker push failed.
    exit /b 1
)

echo.
echo Step 5: Updating ECR latest to the pushed image...
REM Point ECR :latest at the run-specific image in the registry
REM imagetools uses the remote reference instead of a shared local :latest tag, so another run cannot replace it between tag and push
docker buildx imagetools create --prefer-index=false --tag 123456789012.dkr.ecr.us-east-2.amazonaws.com/lidar-tile-generator:latest 123456789012.dkr.ecr.us-east-2.amazonaws.com/lidar-tile-generator:%IMAGE_TAG%
if errorlevel 1 (
    echo Failed to update ECR latest; the run-tagged image %IMAGE_TAG% was pushed, but ECR latest was not updated.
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
