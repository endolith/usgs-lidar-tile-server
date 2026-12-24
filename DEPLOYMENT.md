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
5. **Bucket Versioning**: Enabled — the cold-start refresh replaces `cache/vertical_index.json`, and versioning preserves prior catalogs for recovery or image rollback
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

   The build copies the bundled `vertical_index.json`, `survey_vertical_crs.py`, and `build_vertical_index.py` into the image and downloads the PROJ geoid/EGM2008/VERTCON grids (about 110 MB, from `https://cdn.proj.org`) into the conda PROJ directory. The build **fails** if a grid cannot be fetched, so a broken network does not produce an image that silently returns unconverted heights.

   **The Lambda vertical index refreshes from S3 on cold start.** A fresh `cache/vertical_index.json` (under 24 hours old) is loaded from S3. If it is missing, stale, or invalid, Lambda surveys the EPT metadata for every loaded dataset, rebuilds and validates the index, and uploads it to the same key; the first request after a cold start may take longer while this runs. Warm invocations reuse the in-memory index for tile generation, but before saving a shared tile they compare the S3 catalog ETag with the catalog they loaded. If another worker refreshed the catalog, the old tile is withheld with `Cache-Control: no-store` and the worker reloads the accepted catalog for later requests. Conditional uploads prevent an older worker from overwriting a catalog published while it was surveying; on a conditional conflict the worker reloads and validates the accepted S3 catalog, adopting it only when fresh and failing startup if it cannot be read. Other upload failures log a warning and continue. When startup serves a rebuilt catalog that S3 did not accept (failed-survey fallback, non-conflict upload failure, or an unreadable/invalid S3 object), the worker still answers requests but does not save canonical tiles to S3 and returns `Cache-Control: no-store`, avoiding shared renditions from unaccepted mappings. An unreadable or invalid existing object is left untouched and is not repaired by automatic refresh; operators must fence workers and install a valid catalog (restore and verify a prior version when one exists, or remove the invalid object so a later cold start can survey and publish a replacement). Failed survey rows never publish a degraded catalog: when every failed row has a known mapping in the existing baseline, startup rebuilds from successful rows and preserved baseline records and continues without refreshing S3; if any failed row lacks a known mapping, or the build is invalid, startup fails. The execution role already needs read/write access to this key; the S3 policy in Step 5 covers it. Keep bucket versioning enabled (Step 1). Before rolling back an image or recovering a catalog whose mappings differ from the bundled snapshot, fence writers, then copy the required prior version of `cache/vertical_index.json` back to the current key (for example `aws s3api copy-object --bucket <bucket> --key cache/vertical_index.json --copy-source '<bucket>/cache/vertical_index.json?versionId=<version-id>'`). Copying creates a new object version with a fresh `LastModified`, so cold starts reuse the selected catalog for the freshness window instead of surveying and letting successful results replace its records. Verify with `aws s3api head-object --bucket <bucket> --key cache/vertical_index.json` that `LastModified` is recent. Then replace all warm workers before resuming traffic or writes, keeping the old workers fenced until the replacement workers have loaded the restored catalog; checking `LastModified` alone does not refresh a warm worker's in-memory `VERTICAL_INDEX`. Do not delete the key to restore the bundled snapshot: a missing object starts a survey, and successful results can replace bundled records. Local runs do not refresh from S3 and keep using the bundled `vertical_index.json`.

   **Existing S3 tiles are not regenerated.** The build only replaces the Lambda image; tile JPEGs already stored in the bucket keep the heights they were generated with. CloudFront serves S3 as its primary origin and does not fail over when S3 succeeds, so a tile such as `dsm/18/77027/97567.jpg` can keep its old heights after deployment. After deploying, either delete the affected `{gridMethod}/{z}/{x}/{y}.jpg` objects (they regenerate on the next request) or publish the corrected tiles under new keys. If the tile URLs stay the same, also invalidate the matching CloudFront paths — invalidating CloudFront alone still leaves the old object in S3.

   **Stop outgoing writers before replacing or rolling back tiles.** Deleting/regenerating shared keys or rolling back the conversion while an old Lambda revision is still serving can race: an in-flight invocation of the old code can finish after your cleanup and write an unconverted tile back to S3, which CloudFront will then serve. Before replacing or deleting shared objects, either stop the outgoing revision (or point its alias/version away from production traffic) and wait for in-flight executions to finish, or route writes to a new key prefix/versioned bucket that the old revision cannot touch. Do the same fence in reverse when rolling back so a lingering invocation from the newer revision cannot overwrite the restored tile. If tiles were already generated from a degraded vertical catalog, fixing the code is not enough: replace or invalidate those S3 objects as well.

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
   - `VERTICAL_INDEX_SURVEY_TIMEOUT_SECONDS`: optional positive deadline in seconds for the cold-start EPT metadata survey (default `30`)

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

   Catalog refresh requires `s3:GetObject` and `s3:PutObject` on `cache/vertical_index.json`; tile serving requires read/write access to tile keys. A worker can accept a fresh, valid S3 catalog and publish tiles without catalog write permission; when it must rebuild, inability to update the catalog key leaves it serving local rebuilds without publishing shared tiles. Verify the effective key-scoped grants for each environment, and keep test credentials scoped to test resources rather than reusing production access.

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
4. **Cache policy**: use a cache policy with **Minimum TTL: 0** instead of `Managed-CachingOptimized`. Managed-CachingOptimized's positive minimum TTL overrides `Cache-Control: no-store` from workers serving an unaccepted catalog. Keep caching enabled: accepted responses send `Cache-Control: public, max-age=86400`.
5. **Custom error response for HTTP 500**: set **HTTP error code** to `500` and **Error caching minimum TTL** to `0`. CloudFront ignores `Cache-Control: no-store` for cached error responses and defaults this separate TTL to 10 seconds, which would keep serving a transient failure after generation recovers. Keep normal caching enabled for successful responses.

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
