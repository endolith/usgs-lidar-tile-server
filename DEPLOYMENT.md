# LIDAR Tile Server Deployment Guide

This guide provides step-by-step instructions for deploying a LIDAR DSM tile server using AWS Lambda, API Gateway, S3, and CloudFront.

## Architecture Overview

The tile server uses a serverless architecture:

- **CloudFront**: Serves cached tiles and handles failover
- **S3**: Stores generated tile images
- **API Gateway**: Routes requests to Lambda
- **Lambda**: Generates tiles from USGS 3DEP LIDAR data

Invalid tile URL handling (CloudFront Function) is configured in **Step 6**.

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

## Step 6: CloudFront Function — invalid tile URLs

Source: `tileRequestValidator.js` in this repo.

**Behavior:** Malformed tile paths and unsupported zoom levels → **404** (JSON body). Bare grid-method paths (`/min`, `/min/`, `/max`, …) → **302** to `/`. Supported zoom levels: **18** and **19**.

**Setup:**

1. **CloudFront Console** → **Functions** → **Create function**
2. **Name**: e.g. `lidar-tile-request-validator`
3. Paste `tileRequestValidator.js`, **Save** → **Publish**
4. After the distribution exists (**Step 8**): **Behaviors** → edit the behavior → **Function associations** → **Viewer request** → select this function

**API Gateway GET** should use **Authorization: `NONE`** (Step 7). Callers using the API Gateway **execute-api** hostname hit API Gateway directly and **do not** run this CloudFront Function; only requests through the CloudFront domain get URL validation here.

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
   - **Authorization**: `NONE`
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

Use your CloudFront domain. Examples:

- Valid: `https://your-cloudfront-domain.cloudfront.net/min/19/77030/97566.jpg`
- Invalid zoom (404 at edge): `https://your-cloudfront-domain.cloudfront.net/min/17/77030/97566.jpg`

Tile URL format: `https://your-cloudfront-domain.cloudfront.net/{grid_method}/{zoom}/{x}/{y}.jpg`

## Upgrading a Deployment

The S3 bucket stores every generated tile as a JPEG, and the S3 origin is the primary origin in the `LIDAR-Tiles-With-Lambda` origin group. A tile that already exists in S3 is served directly and never reaches Lambda, so a rendering change only takes effect for tiles that are regenerated.

### Purging rendered `count` and `stdev` tiles

The change that skips the DSM high-pass filter for point-statistic methods (see PR #52) changes how `count` and `stdev` tiles are rendered. Existing JPEGs for those two methods were produced by the old code and will keep the old rendering until they are removed. Purge them when deploying that change:

1. **Delete the affected S3 objects** (keep the rest of the bucket):

   ```bash
   aws s3 rm s3://endolith-usgs-lidar-tiles/count/ --recursive
   aws s3 rm s3://endolith-usgs-lidar-tiles/stdev/ --recursive
   ```

2. **Invalidate the cached edge copies** so CloudFront stops serving the deleted objects:

   ```bash
   aws cloudfront create-invalidation \
     --distribution-id <DISTRIBUTION_ID> \
     --paths "/count/*" "/stdev/*"
   ```

3. **Remove local development caches.** The local backend writes tiles to `./{grid_method}/{zoom}/{x}/{y}.jpg`, so delete the stale `count` and `stdev` directories next to the source:

   ```bash
   rm -rf count stdev
   ```

Do **not** delete `pointclouds/` or `dsms/`. Those hold the downloaded LAZ point clouds and the interpolated GeoTIFF surfaces and are reused across all grid methods, so regenerating tiles from them is cheaper than downloading from USGS again.

The `min`, `max`, and `mean` tiles are unaffected by this rendering change and do not need to be purged.
