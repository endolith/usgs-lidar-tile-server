@echo off
echo ========================================
echo LIDAR Tile Server - Push to ECR
echo ========================================

echo.
echo Step 1: Getting git commit hash for version...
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
REM Label uncommitted trees so local images are not mistaken for clean releases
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
echo Step 2: Building Docker image...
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
echo Step 3: Logging into ECR...
REM aws ecr get-login-password gets a temporary password for Docker login
REM --region us-east-2 specifies the AWS region where our ECR repository is located
REM | docker login --username AWS --password-stdin pipes the password to Docker login
REM 123456789012.dkr.ecr.us-east-2.amazonaws.com is our ECR registry URL
set "ECR_PASSWORD_FILE=%TEMP%\lidar_ecr_password_%RANDOM%.tmp"
aws ecr get-login-password --region us-east-2 > "%ECR_PASSWORD_FILE%"
if errorlevel 1 (
    del "%ECR_PASSWORD_FILE%" 2>nul
    echo ERROR: aws ecr get-login-password failed.
    exit /b 1
)
docker login --username AWS --password-stdin 123456789012.dkr.ecr.us-east-2.amazonaws.com < "%ECR_PASSWORD_FILE%"
if errorlevel 1 (
    del "%ECR_PASSWORD_FILE%" 2>nul
    echo ERROR: docker login failed.
    exit /b 1
)
del "%ECR_PASSWORD_FILE%" 2>nul

echo.
echo Step 4: Tagging image for ECR...
REM docker tag creates a new tag pointing to the same image
REM lidar-tile-generator:latest is our local image
REM 123456789012.dkr.ecr.us-east-2.amazonaws.com/lidar-tile-generator:latest is the ECR repository URL with tag
docker tag lidar-tile-generator:latest 123456789012.dkr.ecr.us-east-2.amazonaws.com/lidar-tile-generator:latest
if errorlevel 1 (
    echo ERROR: docker tag failed.
    exit /b 1
)

echo.
echo Step 5: Pushing to ECR...
REM docker push uploads the tagged image to ECR
REM This may take several minutes depending on image size and internet speed
docker push 123456789012.dkr.ecr.us-east-2.amazonaws.com/lidar-tile-generator:latest
if errorlevel 1 (
    echo ERROR: docker push failed.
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
