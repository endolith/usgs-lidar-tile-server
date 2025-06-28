# AWS Lambda Deployment Guide

## Prerequisites

- Docker installed and running
- AWS CLI configured
- S3 bucket `endolith-usgs-lidar-tiles` created

## Step 1: Test Lambda Function Locally

Test your Lambda function locally using the Runtime Interface Emulator (RIE) - this uses the exact same container that will run on AWS:

```bash
# Start the Lambda container with RIE
docker-compose up lambda

# In another terminal, test the Lambda function
python test_lambda_local.py
```

This will:
- Build and run the Lambda container with RIE on port 9000
- Test the Lambda handler with a sample tile request
- Save the generated tile as `test_lambda_tile.jpg`

**This is the exact same container that will run on AWS Lambda!**

## Step 2: Interactive Debugging (Optional)

If you need to debug interactively:

```bash
# Get an interactive shell in the same container
docker-compose run shell
```

## Step 3: Build and Push to ECR

```bash
# Login to ECR
aws ecr get-login-password --region us-east-1 | docker login --username AWS --password-stdin YOUR_ACCOUNT_ID.dkr.ecr.us-east-1.amazonaws.com

# Create ECR repository
aws ecr create-repository --repository-name lidar-tile-server

# Build and tag the image (same image used for local testing)
docker build -t lidar-tile-server .
docker tag lidar-tile-server:latest YOUR_ACCOUNT_ID.dkr.ecr.us-east-1.amazonaws.com/lidar-tile-server:latest

# Push to ECR
docker push YOUR_ACCOUNT_ID.dkr.ecr.us-east-1.amazonaws.com/lidar-tile-server:latest
```

## Step 4: Create Lambda Function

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

## Step 5: Create IAM Role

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

## Step 6: Create API Gateway

1. Create REST API
2. Create resource `/{grid_method}/{zoom}/{x}/{y}.jpg`
3. Create GET method that integrates with Lambda
4. Deploy to stage (e.g., `prod`)

## Step 7: Create CloudFront Distribution

1. Origin: S3 bucket `endolith-usgs-lidar-tiles`
2. Origin Group: Add API Gateway as failover origin
3. Cache behavior: Forward missing objects to Lambda

## Environment Variables

Set these in Lambda:

- `S3_BUCKET_NAME`: endolith-usgs-lidar-tiles

## Lambda Settings

- **Memory**: 3008 MB (maximum for better performance)
- **Timeout**: 900 seconds (15 minutes)
- **Handler**: `lidar_dsm_tile_server.lambda_handler`

## Troubleshooting

- Check CloudWatch logs for errors
- Verify S3 permissions
- Ensure environment variables are set correctly
- Monitor Lambda memory usage and timeout
- Use `docker-compose run shell` for interactive debugging
- Test locally with RIE before deploying

## Advantages of Single Container Approach

- ✅ **One image**: Same container for local testing and AWS deployment
- ✅ **Identical environments**: Local RIE testing = AWS Lambda
- ✅ **Simple workflow**: Build once, test locally, deploy to AWS
- ✅ **Easy debugging**: Run exact same container locally with RIE
- ✅ **Pre-built geospatial libraries**: GDAL, PDAL, etc. included
