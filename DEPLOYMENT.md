# LIDAR Tile Server Deployment Guide

This guide provides step-by-step instructions for deploying a LIDAR DSM tile server using AWS Lambda, API Gateway, S3, and CloudFront.

## Architecture Overview

The tile server uses a serverless architecture:

- **CloudFront**: Serves cached tiles and handles failover
- **S3**: Stores generated tile images
- **API Gateway**: Routes requests to Lambda
- **Lambda**: Generates tiles from USGS 3DEP LIDAR data
- **CloudFront viewer-request function** (`tileRequestValidator.js`): Validates zoom levels at the edge (and redirects bare grid-method paths to `/`). Replaces the former API Gateway Lambda authorizer.

## Prerequisites

- AWS CLI configured with appropriate permissions
- Docker installed and running
- AWS account with access to Lambda, API Gateway, S3, and CloudFront
- **For local testing**: Runtime Interface Emulator (RIE) installed (see LOCAL_TESTING.md)

## Step 1: Create S3 Bucket

1. **Go to S3 Console** → **Create bucket**
2. **Bucket name**: `endolith-usgs-lidar-tiles` (or your preferred name)
3. **Region**: `us-east-2` (or your preferred region)
4. **Block Public Access**: Keep all blocks enabled (CloudFront will access via OAI)
5. **Bucket Versioning**: Disabled
6. **Default Encryption**: Enabled (SSE-S3)

## Step 2: Create ECR Repository

1. **Go to ECR Console** → **Create repository**
2. **Repository name**: `lidar-tile-generator`
3. **Tag immutability**: Disabled (for easier updates)
4. **Scan on push**: Disabled (optional)

## Step 3: Build and Push Docker Image

1. **Login to ECR**:

   ```bash
   aws ecr get-login-password --region us-east-2 | docker login --username AWS --password-stdin 123456789012.dkr.ecr.us-east-2.amazonaws.com
   ```

2. **Build the image**:

   ```bash
   docker build --platform linux/amd64 --provenance=false -t lidar-tile-generator .
   ```

   **Note**: Use `docker build` (not `docker buildx build`) for consistency with local testing.

3. **Tag for ECR**:

   ```bash
   docker tag lidar-tile-generator:latest 123456789012.dkr.ecr.us-east-2.amazonaws.com/lidar-tile-generator:latest
   ```

4. **Push to ECR**:

   ```bash
   docker push 123456789012.dkr.ecr.us-east-2.amazonaws.com/lidar-tile-generator:latest
   ```

   **Troubleshooting**: If you get a "403 Forbidden" error during push:
   - Make sure you're logged into ECR: `aws ecr get-login-password --region us-east-2 | docker login --username AWS --password-stdin 123456789012.dkr.ecr.us-east-2.amazonaws.com`
   - Verify your AWS credentials have ECR permissions: `aws configure list`
   - Check that the ECR repository exists and you have push permissions

## Step 4: Create Lambda Function

1. **Go to Lambda Console** → **Create function**
2. **Basic Information**:
   - **Function name**: `lidar-tile-generator`
   - **Container image**: Select your ECR image
   - **Architecture**: `x86_64`

3. **Advanced Settings**:
   - **Memory**: `3008 MB`
   - **Timeout**: `900 seconds`

4. **Environment Variables**:
   - `GDAL_DATA`: `/opt/conda/envs/lidar/share/gdal`
   - `PROJ_LIB`: `/opt/conda/envs/lidar/share/proj`
   - `HOME`: `/tmp`
   - `S3_BUCKET_NAME`: `endolith-usgs-lidar-tiles`
   - `CLOUDFRONT_DOMAIN`: `your-cloudfront-domain.cloudfront.net` (replace with your CloudFront domain)

## Step 5: Configure Lambda Permissions

1. **Go to Lambda function** → **Configuration** → **Permissions**
2. **Add S3 permissions** to the execution role:

   ```json
   {
       "Version": "2012-10-17",
       "Statement": [
           {
               "Effect": "Allow",
               "Action": [
                   "s3:GetObject",
                   "s3:PutObject",
                   "s3:DeleteObject"
               ],
               "Resource": "arn:aws:s3:::endolith-usgs-lidar-tiles/*"
           }
       ]
   }
   ```

## Step 6: Create CloudFront Function (zoom validation)

Zoom checks run at CloudFront (viewer request) using `tileRequestValidator.js` in this repo. Malformed paths and unsupported zoom levels get **404 Not Found** at the edge with a small JSON body (this is URL validation, not user authorization). Supported zoom levels are **18** and **19**.

The function also **302-redirects** bare grid-method base URLs (`/min`, `/min/`, `/max`, …) to `/`, which the Lambda authorizer did not do.

1. **Go to CloudFront Console** → **Functions** → **Create function**
2. **Name**: e.g. `lidar-tile-request-validator`
3. **Paste** the contents of `tileRequestValidator.js` (CloudFront Functions use the same `function handler(event) { ... }` shape).
4. **Save** → **Publish** (must publish before association).
5. After you create the distribution (Step 8), **associate** the function:
   - Open the distribution → **Behaviors** → edit the relevant behavior (often **Default (*)**).
   - **Function associations** → **Viewer request** → select your function.

You can remove the **API Gateway Lambda authorizer** from the GET method (**Authorization** → `NONE`) once the CloudFront association is live. Then delete the `ZoomLevelAuthorizer` Lambda if nothing else invokes it.

**Bypassing CloudFront:** API Gateway gives your REST API its own HTTPS hostname, e.g. `https://h102z86dm4.execute-api.us-east-2.amazonaws.com/prod/...`. Anything that calls that host goes **straight to API Gateway**—no CloudFront distribution, no viewer-request function. Only requests to your **CloudFront domain** (e.g. `https://dwd5050r2ul4y.cloudfront.net/...`) run `tileRequestValidator.js`. If the raw `execute-api` URL is public and authorization is `NONE`, unsupported zooms can still reach the tile Lambda; keep that URL private or restrict access if that matters.

## Step 7: Create API Gateway

1. **Go to API Gateway Console** → **Create API**
2. **API type**: `REST API`
3. **API name**: `lidar-tile-generator-api`

### Create Resources and Methods

1. **Create resource structure**:
   - `/` (root)
   - `/{grid_method}`
   - `/{grid_method}/{zoom}`
   - `/{grid_method}/{zoom}/{x}`
   - `/{grid_method}/{zoom}/{x}/{y}`

2. **Create GET method** on `/{grid_method}/{zoom}/{x}/{y}`:
   - **Integration type**: `Lambda Function`
   - **Lambda Function**: `lidar-tile-generator`
   - **Authorization**: `NONE` (zoom validation is enforced by the CloudFront viewer-request function in Step 6)
   - **Enable CORS**: Yes

3. **Create OPTIONS method** for CORS preflight requests

4. **Deploy API** to `prod` stage

## Step 8: Create CloudFront Distribution

1. **Go to CloudFront Console** → **Create Distribution**

### Origins

1. **S3 Origin**:
   - **Origin domain**: `endolith-usgs-lidar-tiles.s3.us-east-2.amazonaws.com`
   - **Origin access**: `Origin access control settings (recommended)`
   - **Create OAC**: Create new origin access control
   - **Bucket policy**: Update bucket policy to allow OAC

2. **API Gateway Origin**:
   - **Origin domain**: `h102z86dm4.execute-api.us-east-2.amazonaws.com`
   - **Origin path**: `/prod`
   - **Protocol**: `HTTPS only`

### Origin Group

1. **Create origin group**:
   - **Name**: `LIDAR-Tiles-With-Lambda`
   - **Primary origin**: S3 origin
   - **Secondary origin**: API Gateway origin
   - **Failover criteria**: `403, 404, 500, 502, 503, 504`

### Cache Behavior

1. **Path pattern**: `Default (*)`
2. **Origin**: `LIDAR-Tiles-With-Lambda`
3. **Viewer protocol policy**: `HTTP and HTTPS`
4. **Cache policy**: `Managed-CachingOptimized`

## Step 9: Test the Deployment

### Local Testing Setup

Before deploying, test locally using the Runtime Interface Emulator:

1. **Set environment variables** (PowerShell):

   ```powershell
   $env:AWS_ACCESS_KEY_ID="your_access_key_id"
   $env:AWS_SECRET_ACCESS_KEY="your_secret_access_key"
   $env:CLOUDFRONT_DOMAIN="your-cloudfront-domain.cloudfront.net"
   ```

2. **Run local test**:

   ```bash
   test_lambda.bat
   ```

3. **Verify output**: Check for successful tile generation and S3 caching

### Production Testing

### Valid Requests

- `https://your-cloudfront-domain.cloudfront.net/min/19/77030/97566.jpg`
- `https://your-cloudfront-domain.cloudfront.net/max/18/77028/97564.jpg`

### Invalid URLs (404 from CloudFront edge)

- `https://your-cloudfront-domain.cloudfront.net/min/17/77030/97566.jpg` (unsupported zoom)
- `https://your-cloudfront-domain.cloudfront.net/min/19/77030/97566.png` (unsupported format)

Requests that pass zoom validation but fail format checks may still reach the tile Lambda and get an error there.

## Configuration Summary

### Lambda Functions

- **Main Function**: `lidar-tile-generator` (3008 MB, 900s timeout)

### API Gateway

- **API**: `lidar-tile-generator-api` (h102z86dm4)
- **Stage**: `prod`
- **GET** `/{grid_method}/{zoom}/{x}/{y}`: no Lambda authorizer (zoom enforced at CloudFront)

### CloudFront

- **Distribution**: `LidarTilesDistribution`
- **Viewer-request function**: zoom validation + base-path redirects (`tileRequestValidator.js`)
- **Origin Group**: `LIDAR-Tiles-With-Lambda` with S3 + API Gateway failover
- **Cache Policy**: `Managed-CachingOptimized`

### S3

- **Bucket**: `endolith-usgs-lidar-tiles`
- **Access**: Origin Access Control (OAC)

## URL Structure

- **Format**: `https://your-cloudfront-domain.cloudfront.net/{grid_method}/{zoom}/{x}/{y}.jpg`

## Performance Optimizations

1. **CloudFront viewer-request function**: Returns **404** for malformed tile paths and unsupported zoom levels at the edge (no Lambda authorizer invoke)
2. **CloudFront Caching**: Caches tiles at edge locations
3. **S3 Origin**: Serves existing tiles directly from S3
4. **Failover**: API Gateway Lambda generates missing tiles on-demand
