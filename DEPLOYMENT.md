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

   **Linux/macOS (Bash) or Windows (PowerShell):**

   ```bash
   aws ecr get-login-password --region us-east-2 | docker login --username AWS --password-stdin 123456789012.dkr.ecr.us-east-2.amazonaws.com
   ```

2. **Build the image**:

   **Linux/macOS (Bash):**

   ```bash
   if ! SERVER_VERSION="$(git rev-parse --short HEAD)"; then
     echo "git rev-parse failed" >&2
     exit 1
   fi
   if ! GIT_STATUS="$(git status --porcelain)"; then
     echo "git status failed" >&2
     exit 1
   fi
   if [ -n "$GIT_STATUS" ]; then SERVER_VERSION="${SERVER_VERSION}-dirty"; fi
   docker build --platform linux/amd64 --provenance=false --build-arg SERVER_VERSION="$SERVER_VERSION" -t lidar-tile-generator .
   ```

   **Windows (PowerShell):**

   ```powershell
   & {
     $SERVER_VERSION = git rev-parse --short HEAD
     if ($LASTEXITCODE -ne 0) { throw "git rev-parse failed" }
     $GIT_STATUS = git status --porcelain
     if ($LASTEXITCODE -ne 0) { throw "git status failed" }
     if ($GIT_STATUS) { $SERVER_VERSION = "$SERVER_VERSION-dirty" }
     docker build --platform linux/amd64 --provenance=false --build-arg "SERVER_VERSION=$SERVER_VERSION" -t lidar-tile-generator .
   }
   ```

   **Note**: Use `docker build` (not `docker buildx build`) for consistency with local testing. Pass the short git commit as `SERVER_VERSION` so tile EXIF metadata records the deployed commit. The Bash and PowerShell commands and Windows helpers append `-dirty` when there are uncommitted changes; deploy only from a clean checkout so the recorded commit matches the copied source.

   **If the build fails, stop before tagging or pushing.** Otherwise the existing `lidar-tile-generator:latest` image could be tagged and published under the ECR `latest` tag even though this commit never built.

3. **Tag for ECR**:

   **Linux/macOS (Bash) or Windows (PowerShell):**

   ```bash
   docker tag lidar-tile-generator:latest 123456789012.dkr.ecr.us-east-2.amazonaws.com/lidar-tile-generator:latest
   ```

4. **Push to ECR**:

   **Linux/macOS (Bash) or Windows (PowerShell):**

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

1. **Set environment variables**:

   **Linux/macOS (Bash):**

   ```bash
   export AWS_ACCESS_KEY_ID="your_access_key_id"
   export AWS_SECRET_ACCESS_KEY="your_secret_access_key"
   # Long-term keys: clear any session token left over from an earlier session.
   unset AWS_SESSION_TOKEN
   # Temporary credentials: uncomment the next line. It must follow the unset line.
   # export AWS_SESSION_TOKEN="your_session_token"
   export AWS_DEFAULT_REGION="us-east-2"
   export CLOUDFRONT_DOMAIN="your-cloudfront-domain.cloudfront.net"
   export S3_BUCKET_NAME="your-test-bucket"
   ```

   **Windows (PowerShell):**

   ```powershell
   $env:AWS_ACCESS_KEY_ID = "your_access_key_id"
   $env:AWS_SECRET_ACCESS_KEY = "your_secret_access_key"
   # Long-term keys: clear any session token left over from an earlier session.
   Remove-Item Env:AWS_SESSION_TOKEN -ErrorAction SilentlyContinue
   # Temporary credentials: uncomment the next line. It must follow the Remove-Item line.
   # $env:AWS_SESSION_TOKEN = "your_session_token"
   $env:AWS_DEFAULT_REGION = "us-east-2"
   $env:CLOUDFRONT_DOMAIN = "your-cloudfront-domain.cloudfront.net"
   $env:S3_BUCKET_NAME = "your-test-bucket"
   ```

   Use a separate test bucket and AWS credentials scoped to that bucket only. The `test_lambda.bat` helper validates that `S3_BUCKET_NAME` names a non-production bucket and forwards it to the container; manual launch commands must pass the same checked `S3_BUCKET_NAME` to `docker run`. `test_lambda_local.py` inspects the container publishing TCP port 9000 on `localhost` and refuses to run when its `S3_BUCKET_NAME` does not match or the port is bound only to other host addresses. It invokes the Lambda inside that verified container with `docker exec`. The handler refuses to start when `S3_BUCKET_NAME` is unset, but it does not itself reject the production bucket name.

2. **Run local test**:

   Follow the Docker testing steps in [LOCAL_TESTING.md](LOCAL_TESTING.md). On Windows, `.\test_lambda.bat` works with both long-term credentials from the variables above and temporary credentials in `AWS_SESSION_TOKEN`; it forwards the token when set and clears a stale token when unset. Use a separate test bucket for `S3_BUCKET_NAME` and credentials that cannot write to the production bucket.

3. **Verify output**: Check for successful tile generation and S3 caching

### Production Testing

Use your CloudFront domain. Examples:

- Valid: `https://your-cloudfront-domain.cloudfront.net/min/19/77030/97566.jpg`
- Invalid zoom (404 at edge): `https://your-cloudfront-domain.cloudfront.net/min/17/77030/97566.jpg`

Tile URL format: `https://your-cloudfront-domain.cloudfront.net/{grid_method}/{zoom}/{x}/{y}.jpg`
