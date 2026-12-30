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
   docker build --platform linux/amd64 --provenance=false --build-arg SERVER_VERSION="$(git rev-parse --short HEAD)" -t lidar-tile-generator .
   ```

   Pass the current commit as `SERVER_VERSION` so the image label and tile EXIF metadata record the generator version.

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

**Behavior:** Malformed tile paths and unsupported zoom levels → **404** (JSON body). Bare grid-method paths (`/min`, `/min/`, `/max`, …) → **302** to `/`. Supported zoom levels: **0** through **22**. The Lambda handler independently enforces the grid-method allowlist (**404**), supported zoom range (**400**), and 3DEP coverage (**302** to `/no_data.jpg`) for API Gateway calls that bypass CloudFront.

**Setup:**

1. **CloudFront Console** → **Functions** → **Create function**
2. **Name**: e.g. `lidar-tile-request-validator`
3. Paste `tileRequestValidator.js`, **Save** → **Publish**
4. After the distribution exists (**Step 8**): **Behaviors** → edit the behavior → **Function associations** → **Viewer request** → select this function

**API Gateway GET** should use **Authorization: `NONE`** (Step 7). Callers using the API Gateway **execute-api** hostname hit API Gateway directly and **do not** run this CloudFront Function; Lambda still validates the grid method, zoom range, and 3DEP coverage, while malformed path handling in the CloudFront Function applies only to requests through the CloudFront domain.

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
4. **Cache policy**: Create a custom cache policy (for example, `LIDAR-Tiles-Cache`) with **Minimum TTL** `0`, **Default TTL** `86400`, and **Maximum TTL** `31536000`. A zero minimum TTL lets CloudFront honor the Lambda's `Cache-Control: no-store` response for tiles whose EXIF metadata failed, while complete tiles are still cached for 24 hours. Avoid `Managed-CachingOptimized`, whose positive minimum TTL overrides `no-store`.

## Step 9: Refresh Existing Public Tiles

The Lambda handler writes public tiles to S3 with `IfNoneMatch='*'`, so it never overwrites an existing key. CloudFront invalidation alone only clears edge copies; the next cache miss fetches the old S3 object again.

Before deleting any public tile, stop routing traffic to the old Lambda version and wait for all in-flight invocations to finish. An invocation that started before the deployment can still upload a tile after the deletion, recreating a stale key, and draining afterward does not remove that tile. Bumping `RESOLUTION_SCHEME` gives new invocations a new local cache directory, but it does not stop already-running old invocations from repopulating unchanged S3 keys.

Then delete the affected public tile paths from S3 and create a CloudFront invalidation for the same paths. For example, to replace every public tile for the `min` grid method:

```bash
aws s3 rm "s3://endolith-usgs-lidar-tiles/min/" --recursive
aws cloudfront create-invalidation \
  --distribution-id YOUR_DISTRIBUTION_ID \
  --paths "/min/*"
```

Delete only the grid methods and zoom levels whose rendering changed. The `v2` prefix applies only to local and Lambda caches, not public S3 keys.

Changes that only add or change tile EXIF metadata need the same refresh. Existing tiles are not rendered again: `generate_tile()` returns a cached JPEG before embedding metadata, and the Lambda handler does not overwrite an existing S3 key. For local testing, clear the affected `./v2/{method}` caches before deleting tiles, or a stale cached JPEG can be uploaded back to S3 after the deletion:

```bash
for method in min max mean idw count stdev; do
  rm -rf "v2/$method"
done
```

This loop clears only the local `./v2` caches used for local testing, not the Lambda `/tmp/v2` caches in each execution environment; production relies on draining old invocations before deletion. When checking a metadata change with a direct local test (see [LOCAL_TESTING.md](LOCAL_TESTING.md)), delete the corresponding `./v2/{method}` directory first so the test does not read a pre-change JPEG.

### Tile cache migration after a resolution-scheme change

`RESOLUTION_SCHEME` versions Lambda's local `/tmp` caches only. Generated tiles in S3 keep their unchanged `{grid_method}/{zoom}/{x}/{y}.jpg` keys, and CloudFront checks the S3 origin before invoking Lambda. After deploying a change that bumps `RESOLUTION_SCHEME` and draining old invocations as described above, delete the old generated tiles and invalidate their CloudFront paths; otherwise viewers keep receiving old-resolution tiles without the new metadata, or old invocations recreate them.

Preserve non-tile objects such as `no_data.jpg` and `cache/resources.geojson`. Deleting the six grid-method prefixes removes only generated tiles:

```bash
# Stop before invalidation if any prefix deletion fails.
set -euo pipefail
BUCKET=endolith-usgs-lidar-tiles
DISTRIBUTION_ID=your-distribution-id
for method in min max mean idw count stdev; do
  aws s3 rm "s3://$BUCKET/$method/" --recursive
done
aws cloudfront create-invalidation \
  --distribution-id "$DISTRIBUTION_ID" \
  --paths "/min/*" "/max/*" "/mean/*" "/idw/*" "/count/*" "/stdev/*"
```

### Local rendered-tile caches

Local runs cache rendered JPEGs under `./v2/{grid_method}/{zoom}/{x}/{y}.jpg`, while Lambda keeps its copies under `/tmp/v2/...`. After a rendering change, remove only the affected grid-method directories so stale local JPEGs cannot be served. For example:

```bash
rm -rf ./v2/count
```

Keep the shared `pointclouds/` and `dsms/` directories for rendering-only changes. `pointclouds/` holds downloaded LiDAR point clouds, and its cache key covers only the AOI (area of interest), dataset names and point-cloud resolution. After a change to the point-cloud pipeline stages, delete the affected `pointclouds/{RESOLUTION_SCHEME}` entries or bump `RESOLUTION_SCHEME`. `dsms/` holds the intermediate digital surface model (height raster) files used to regenerate tiles, so removing it forces reprocessing even for unaffected zoom levels. Also keep `3dep_cache.pkl` and `resources.geojson` locally, and `no_data.jpg` and `cache/resources.geojson` in S3; the six grid-method prefixes are the only rendered-tile paths.

Inside Lambda, `/tmp` is per-execution-environment and cannot be cleared with S3 or CloudFront commands. Bumping `RESOLUTION_SCHEME` changes the cached path prefix so existing `/tmp` copies are ignored.

## Step 10: Test the Deployment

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

3. **Verify output**: Confirm the Lambda returned tiles, then check S3 caching and EXIF metadata independently. The local smoke test reports success after saving the response JPEG even if metadata embedding failed; in that case the tile is served but deliberately not uploaded. Verify the test bucket contains the expected key (for example `aws s3api head-object --bucket YOUR_TEST_BUCKET --key min/18/77154/98583.jpg`) and inspect the saved JPEG's EXIF (for example with `exiftool test_lambda_tile_min.jpg`) before treating the test as complete.

### Production Testing

Use your CloudFront domain. Examples:

- Valid: `https://your-cloudfront-domain.cloudfront.net/min/19/77030/97566.jpg`
- Invalid zoom (404 at edge; 400 from API Gateway directly): `https://your-cloudfront-domain.cloudfront.net/min/23/77030/97566.jpg`

Tile URL format: `https://your-cloudfront-domain.cloudfront.net/{grid_method}/{zoom}/{x}/{y}.jpg`
