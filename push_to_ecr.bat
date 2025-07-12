@echo off
echo ========================================
echo LIDAR Tile Server - Push to ECR
echo ========================================

echo.
echo Step 1: Building Docker image...
REM --platform linux/amd64 required because mercantile/geopandas only support x86_64 (GDAL/PDAL support ARM64 but Python wrappers don't)
REM --provenance=false tells Docker not to add extra metadata that Lambda doesn't like
REM -t lidar-tile-generator tags the image with our name
docker build --platform linux/amd64 --provenance=false -t lidar-tile-generator .

echo.
echo Step 2: Logging into ECR...
REM aws ecr get-login-password gets a temporary password for Docker login
REM --region us-east-2 specifies the AWS region where our ECR repository is located
REM | docker login --username AWS --password-stdin pipes the password to Docker login
REM 123456789012.dkr.ecr.us-east-2.amazonaws.com is our ECR registry URL
aws ecr get-login-password --region us-east-2 | docker login --username AWS --password-stdin 123456789012.dkr.ecr.us-east-2.amazonaws.com

echo.
echo Step 3: Tagging image for ECR...
REM docker tag creates a new tag pointing to the same image
REM lidar-tile-generator:latest is our local image
REM 123456789012.dkr.ecr.us-east-2.amazonaws.com/lidar-tile-generator:latest is the ECR repository URL with tag
docker tag lidar-tile-generator:latest 123456789012.dkr.ecr.us-east-2.amazonaws.com/lidar-tile-generator:latest

echo.
echo Step 4: Pushing to ECR...
REM docker push uploads the tagged image to ECR
REM This may take several minutes depending on image size and internet speed
docker push 123456789012.dkr.ecr.us-east-2.amazonaws.com/lidar-tile-generator:latest

echo.
echo ========================================
echo Push complete!
echo ========================================
echo.
echo Next steps:
echo 1. Update your Lambda function to use the new image
echo 2. Test the deployment with: test_lambda.bat
echo.
