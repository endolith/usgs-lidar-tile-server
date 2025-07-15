# AWS Lambda Container Deployment Guide

## Prerequisites

- Docker installed and running
- AWS CLI configured
- S3 bucket `endolith-usgs-lidar-tiles` created

## Step 1: Test Locally

```bash
# Test the container locally
docker-compose run test

# Or get an interactive shell for debugging
docker-compose run shell
```

## Step 2: Build and Push to ECR

```bash
# Login to ECR
aws ecr get-login-password --region us-east-1 | docker login --username AWS --password-stdin YOUR_ACCOUNT_ID.dkr.ecr.us-east-1.amazonaws.com

# Create ECR repository
aws ecr create-repository --repository-name lidar-tile-server

# Build and tag the image
docker build -t lidar-tile-server .
docker tag lidar-tile-server:latest YOUR_ACCOUNT_ID.dkr.ecr.us-east-1.amazonaws.com/lidar-tile-server:latest

# Push to ECR
docker push YOUR_ACCOUNT_ID.dkr.ecr.us-east-1.amazonaws.com/lidar-tile-server:latest
```

## Step 3: Create Lambda Function

```bash
# Create Lambda function using container image
aws lambda create-function \
  --function-name lidar-tile-server \
  --package-type Image \
  --code ImageUri=YOUR_ACCOUNT_ID.dkr.ecr.us-east-1.amazonaws.com/lidar-tile-server:latest \
  --role arn:aws:iam::YOUR_ACCOUNT_ID:role/lambda-execution-role \
  --timeout 900 \
  --memory-size 3008 \
  --environment Variables='{S3_BUCKET_NAME=endolith-usgs-lidar-tiles}'
```

**Important**: The Lambda handler function is `lidar_dsm_tile_server.lambda_handler`

## Step 4: Create IAM Role

Create an IAM role with these permissions:

```json
{
  "Version": "2012-10-17",
  "Statement": [
    {
      "Effect": "Allow",
      "Action": [
        "logs:CreateLogGroup",
        "logs:CreateLogStream",
        "logs:PutLogEvents"
      ],
      "Resource": "arn:aws:logs:*:*:*"
    },
    {
      "Effect": "Allow",
      "Action": [
        "s3:GetObject",
        "s3:PutObject",
        "s3:HeadObject"
      ],
      "Resource": "arn:aws:s3:::endolith-usgs-lidar-tiles/*"
    }
  ]
}
```

## Step 5: Create API Gateway

1. Create REST API
2. Create resource `/{grid_method}/{zoom}/{x}/{y}.jpg`
3. Create GET method that integrates with Lambda
4. Deploy to stage (e.g., `prod`)

## Step 6: Create CloudFront Distribution

1. Origin: S3 bucket `endolith-usgs-lidar-tiles`
2. Origin Group: Add API Gateway as failover origin
3. Cache behavior: Forward missing objects to Lambda

## Environment Variables

Set these in Lambda:

- `S3_BUCKET_NAME`: endolith-usgs-lidar-tiles

## Local Development

```bash
# Test the container locally
docker-compose run test

# Get interactive shell for debugging
docker-compose run shell
```

## Advantages of Container Approach

- ✅ **Simple setup**: Just build and deploy container
- ✅ **Identical environments**: Local testing = Production
- ✅ **Easy debugging**: Run exact same container locally
- ✅ **No build scripts**: No package extraction needed
- ✅ **Pre-built geospatial libraries**: GDAL, PDAL, etc. included

## Notes

- Lambda timeout: 15 minutes (900 seconds)
- Memory: 3008 MB (maximum for better performance)
- Handler: `lidar_dsm_tile_server.lambda_handler`

## Troubleshooting

- Check CloudWatch logs for errors
- Verify S3 permissions
- Ensure environment variables are set correctly
- Monitor Lambda memory usage and timeout
- Use `docker-compose run shell` for interactive debugging
