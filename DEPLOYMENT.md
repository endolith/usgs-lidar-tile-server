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

   **Build-time dependency**: The image downloads 16 pinned PROJ height-conversion grids (~112 MB) from `https://cdn.proj.org` during the build. The build fails if the CDN is unreachable or a downloaded file fails its size or SHA-256 check, so the build host needs network access to `cdn.proj.org`.
   The build copies the bundled `vertical_index.json`, `survey_vertical_crs.py`, and `build_vertical_index.py` into the image and installs the PROJ grids in the conda PROJ directory.

   **The Lambda vertical index refreshes from S3 on cold start.** Freshness, survey timeout, preservation, upload conflicts, failure fallback, and publication-fencing behavior are documented in [README.md's Vertical Datums section](README.md#vertical-datums). Deployment-specific requirements: the execution role needs read/write access to `cache/vertical_index.json` (Step 5 policy), and bucket versioning must stay enabled (Step 1). If the existing object is unreadable or invalid, automatic refresh leaves it untouched; fence worker writes, then restore and verify a prior version or remove the invalid object so a later cold start can survey and publish a replacement. If fetching the object fails and the following conditional create conflicts, startup fails when the accepted catalog cannot be reloaded; the worker does not serve the local rebuild. Before rolling back an image or recovering a catalog whose mappings differ from the bundled snapshot, fence writers, then copy the required prior version of `cache/vertical_index.json` back to the current key (for example `aws s3api copy-object --bucket <bucket> --key cache/vertical_index.json --copy-source '<bucket>/cache/vertical_index.json?versionId=<version-id>'`), which gives it a fresh `LastModified`; verify with `aws s3api head-object --bucket <bucket> --key cache/vertical_index.json` that it is recent. Then replace all warm workers before resuming traffic or writes, keeping the old workers fenced until the replacements have loaded the restored catalog; checking `LastModified` alone does not refresh a warm worker's in-memory `VERTICAL_INDEX`. Do not delete the key to restore the bundled snapshot: a missing object starts a survey, and successful results can replace bundled records. Local runs do not refresh from S3 and use the bundled `vertical_index.json`.

   **Bootstrapping when the cold-start survey keeps failing.** If a runtime dataset is missing from the baseline or only has an assumed (`assume: true`) record, and the EPT metadata survey fails, times out, or returns no usable vertical WKT, cold start intentionally refuses to serve or publish unverified heights. Produce and reconcile a verified candidate offline in a working environment:

   1. **Fence all production writers first** (stop old workers or route traffic away) before taking the comparison snapshot. With a routine refresh unable to land, no new S3 mapping can appear between review and promotion.
   2. While fenced, capture the current accepted catalog and its ETag, then seed the builder's local output with that catalog so records it preserves are retained: `ETAG=$(aws s3api head-object --bucket <bucket> --key cache/vertical_index.json --query ETag --output text)` and `aws s3api get-object --bucket <bucket> --key cache/vertical_index.json vertical_index.json`. If the bundled snapshot has known records absent from S3, seed their union too (the builder preserves every known record present in its local output file).
   3. Capture the runtime dataset inventory, which can differ from a local `resources.geojson`: download the cached inventory the workers use (`aws s3api get-object --bucket <bucket> --key cache/resources.geojson runtime_resources.geojson`), or copy `/tmp/resources.geojson` from a fenced worker; if no cache exists, use the runtime's upstream boundaries URL. Run `python survey_vertical_crs.py --geojson runtime_resources.geojson --out vcrs_survey.jsonl` and `python build_vertical_index.py vcrs_survey.jsonl --out vertical_index.json`. The builder preserves known mappings in the output file and fills the repaired dataset from survey results.
   4. Verify the candidate covers every name in the runtime inventory and reconcile the **full** candidate against the fenced S3 catalog, not only the dataset being repaired: every known (`assume: false`) S3 record must retain its datum, and every previously failed/assumed runtime dataset must now be verified with `assume: false`. For example, check coverage before promotion:
      ```python
      import json
      runtime = json.load(open("runtime_resources.geojson"))
      required = {f["properties"]["name"] for f in runtime["features"]}
      datasets = json.load(open("vertical_index.json"))["datasets"]
      missing = sorted(required - datasets.keys())
      if missing:
          raise SystemExit(f"candidate misses runtime datasets: {missing}")
      ```
      Do not promote a candidate that misses a runtime dataset, regresses another dataset to `assume: true`, or changes its datum without evidence.
   5. Upload the reconciled candidate conditionally so it can replace only the object reviewed: `aws s3api put-object --bucket <bucket> --key cache/vertical_index.json --body vertical_index.json --if-match "$ETAG"` (use `--if-none-match "*"` if no catalog existed when fenced). If the condition fails, keep writers fenced, re-read the catalog and ETag, redo the reconciliation against the new object, and retry; never fall back to an unconditional overwrite.
   6. Read the promoted object back (`aws s3api get-object --bucket <bucket> --key cache/vertical_index.json promoted_vertical_index.json`), compare its bytes/contents with the reviewed candidate, and check `aws s3api head-object` reports a recent `LastModified`. Replace warm workers, confirm they accepted the catalog, and only then resume traffic and writes.

   The S3 upload restores both serving and shared publication: replacement workers adopt the fresh accepted catalog and can publish tiles. A bundle-only recovery is different: if a verified catalog is rebuilt into the image and deployed without uploading it to S3, and the runtime survey still fails, startup serves from the unaccepted local rebuild with `Cache-Control: no-store` and does not publish either the catalog or canonical JPEGs. That branch restores request service only, not shared publication; upload the reconciled catalog to S3 (or repair upstream metadata so an accepted refresh succeeds) before expecting shared caching to resume. If upstream metadata cannot be retrieved for a dataset, leave its mapping unverified and keep the startup guard in place instead of promoting an assumed record.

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

   Catalog refresh requires `s3:GetObject` and `s3:PutObject` on `cache/vertical_index.json`; tile serving requires read/write access to tile keys. A worker can accept a fresh, valid S3 catalog and publish tiles without catalog write permission; when it must rebuild, inability to update the catalog key leaves it serving local rebuilds without publishing shared tiles. Verify the effective key-scoped grants for each environment, and keep test credentials scoped to test resources rather than reusing production access: test identities used by local smoke runs and Compose must be explicitly denied both `s3:PutObject` on `cache/vertical_index.json` and writes to production tile keys (the `{method}/{zoom}/{x}/{y}.jpg` prefix), not just catalog writes. An initialized test Lambda that can read a fresh catalog and write tiles can commit a candidate JPEG to live keys before cutover, and stopping its container does not remove that object.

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
   $env:S3_BUCKET_NAME="your-test-bucket"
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
