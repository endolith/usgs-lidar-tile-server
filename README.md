# usgs-lidar-tile-generator

Python-based AWS Lambda function and server configuration that downloads USGS 3DEP LIDAR point clouds, processes them into Digital Surface Model (DSM) rasters, and generates [slippy map](https://en.wikipedia.org/wiki/Tiled_web_map) tiles. Intended to reveal terrain features (buildings, cliffs) that would otherwise be hidden under vegetation, in OpenStreetMap iD Editor.

## Features

- **Web mapping tiles**: 256x256 JPG tiles in standard web mapping format
- **USGS 3DEP data**: Processes raw LIDAR point cloud data
  - **Multiple gridding methods**: min, max, stdev, mean, IDW, count
  - **EXIF metadata**: Dataset information and elevation statistics embedded in tiles
- **Serverless**: AWS Lambda with automatic scaling
  - **Container-based**: Docker deployment
- **S3 caching**: Tiles cached for subsequent access
- **No-data handling**: Redirects to explanatory tile for areas without LIDAR data

### Advantages over other tile sources

| Others | This project |  |
|----------------|---------------------|----------------|
| ![Statue of Liberty removed in USGS Hillshade](public/usgs-hillshade-statue-of-liberty.jpg) | ![Statue of Liberty min](https://dwd5050r2ul4y.cloudfront.net/min/18/77154/98583.jpg) | USGS DEM erases buildings and interpolates the missing hole, while this keeps them, for accurate tracing in OSM. |
| ![Trapps shadowy in USGS Hillshade](public/usgs-hillshade-the-trapps.jpg) | ![Trapps min](https://dwd5050r2ul4y.cloudfront.net/min/19/154107/195131.jpg) | USGS Hillshade sometimes hides cliff details in completely black shadows |
| ![Rumney low-res in USGS Hillshade](public/usgs-hillshade-rumney.jpg) | ![Rumney min](https://dwd5050r2ul4y.cloudfront.net/min/18/78762/95520.jpg) | This has higher resolution in some areas (but missing data in others) |
| ![Trapps smeared in Esri World Imagery](public/esri-world-imagery-the-trapps-2025-11-20.jpg) | ![Trapps min](https://dwd5050r2ul4y.cloudfront.net/min/18/77055/97563.jpg) | Satellite imagery of cliffs is often skewed by the angle of the satellite camera and difficult to tell where the cliff is.  LIDAR scans from helicopters have ~1 m accuracy. |
| ![East Marion NYS hillshade](public/hillshade-east-marion.jpg) | ![East Marion min](https://dwd5050r2ul4y.cloudfront.net/min/18/78384/98150.jpg) | Doesn't filter out things over water. |

## Disclaimer

Geospatial stuff and web stuff are not my area of expertise, and this was written with a lot of help from AI.  I just wanted it to exist and couldn't find anything that already did what I want.  It may have major problems with the processing, server security practices, etc.

## Quick Start

### Local Testing

To inspect tiles live in iD Editor, install Flask into the `lidar` environment and run `python local_tile_server.py`, then use `http://<lan-ip>:5000/min/{zoom}/{x}/{y}.jpg` as the custom tile URL. See [LOCAL_TESTING.md](LOCAL_TESTING.md#option-2-local-flask-server-for-id-editor).

For Lambda invocation testing:

#### Step 1: Install RIE locally

**Linux/macOS (Bash):**

```bash
mkdir -p "$HOME/.aws-lambda-rie"
curl -fsSL -o "$HOME/.aws-lambda-rie/aws-lambda-rie" https://github.com/aws/aws-lambda-runtime-interface-emulator/releases/latest/download/aws-lambda-rie
chmod +x "$HOME/.aws-lambda-rie/aws-lambda-rie"
```

**Windows (PowerShell):**

```powershell
New-Item -ItemType Directory -Force -Path "$env:USERPROFILE\.aws-lambda-rie" | Out-Null
Invoke-WebRequest -OutFile "$env:USERPROFILE\.aws-lambda-rie\aws-lambda-rie" https://github.com/aws/aws-lambda-runtime-interface-emulator/releases/latest/download/aws-lambda-rie
```

#### Step 2: Build and test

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
docker rm -f lidar-tile-generator-container 2>/dev/null || true
docker run -d --name lidar-tile-generator-container -v "$HOME/.aws-lambda-rie:/aws-lambda" -p 9000:8080 --entrypoint /aws-lambda/aws-lambda-rie -e AWS_ACCESS_KEY_ID -e AWS_SECRET_ACCESS_KEY -e AWS_SESSION_TOKEN -e AWS_DEFAULT_REGION -e CLOUDFRONT_DOMAIN -e S3_BUCKET_NAME lidar-tile-generator conda run -n lidar python -m awslambdaric lidar_tile_generator.lambda_handler
python test_lambda_local.py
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

.\test_lambda.bat
```

The Windows `test_lambda.bat` helper verifies the separate test bucket, builds and runs the container, and prints the container logs after testing, including when the tests fail. It forwards `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `CLOUDFRONT_DOMAIN`, and `S3_BUCKET_NAME` by name so their values are not expanded into Docker's process arguments, forwards `AWS_SESSION_TOKEN` when set, and explicitly clears the token when unset so a stale host token cannot break long-term credentials. It stops with a nonzero exit status if the Git metadata lookup, build, container start, or Python smoke test fails. Use a separate test bucket for `S3_BUCKET_NAME` and credentials that cannot write to the production bucket. `test_lambda_local.py` refuses to run unless `S3_BUCKET_NAME` is set and is not `endolith-usgs-lidar-tiles`, and it verifies that the container publishing TCP port 9000 on `localhost` uses the same test bucket. It invokes the Lambda inside that verified container with `docker exec`, rather than sending requests through the host port, so replacing the container cannot redirect requests to an unverified container. The Bash and PowerShell build commands and Windows helpers append `-dirty` to `SERVER_VERSION` when the working tree has uncommitted changes; build release images from a clean checkout.

For detailed local testing instructions, see [LOCAL_TESTING.md](LOCAL_TESTING.md)

### Deployment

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
docker tag lidar-tile-generator:latest YOUR_ACCOUNT.dkr.ecr.REGION.amazonaws.com/lidar-tile-generator:latest
docker push YOUR_ACCOUNT.dkr.ecr.REGION.amazonaws.com/lidar-tile-generator:latest
```

**Windows (PowerShell):**

```powershell
$SERVER_VERSION = git rev-parse --short HEAD
if ($LASTEXITCODE -ne 0) { throw "git rev-parse failed" }
$GIT_STATUS = git status --porcelain
if ($LASTEXITCODE -ne 0) { throw "git status failed" }
if ($GIT_STATUS) { $SERVER_VERSION = "$SERVER_VERSION-dirty" }
docker build --platform linux/amd64 --provenance=false --build-arg "SERVER_VERSION=$SERVER_VERSION" -t lidar-tile-generator .
docker tag lidar-tile-generator:latest YOUR_ACCOUNT.dkr.ecr.REGION.amazonaws.com/lidar-tile-generator:latest
docker push YOUR_ACCOUNT.dkr.ecr.REGION.amazonaws.com/lidar-tile-generator:latest
```

Build release images from a clean checkout; a `-dirty` suffix records that uncommitted changes were included.

**For detailed deployment instructions, see [DEPLOYMENT.md](DEPLOYMENT.md)**

## Architecture

```mermaid
flowchart TD
    WebClient -->|Request Tile| TileUrlGate[Reject Invalid Tile URLs]
    TileUrlGate -->|404| WebClient
    TileUrlGate -->|ok| TileCache
    TileCache -->|Deliver Tile| WebClient

    subgraph AWS["AWS Infrastructure"]
        TileUrlGate
        TileCache[CloudFront Tile Cache]
        TileBucket[(S3 Tile Bucket)]
        APIGateway[API Gateway]
        ContainerLambda[Container Lambda]
        USGSCache[CloudFront USGS Cache]
    end

    TileCache -->|Cache Miss| TileBucket
    TileBucket -->|Has Tile| TileCache
    TileBucket -->|Missing| APIGateway

    APIGateway --> ContainerLambda

    ContainerLambda -->|Save Tile| TileBucket
    ContainerLambda -->|Return Tile| TileCache

    ContainerLambda -->|Fetch Data| USGSCache
    USGSCache -->|Return Data| ContainerLambda

    USGSCache -->|Cache Miss| USGSS3[(USGS 3DEP S3)]
    USGSS3 -->|Return Data| USGSCache
```

Implemented as `tileRequestValidator.js` (a CloudFront Function on the **viewer request** event—runs before cache lookup). See [DEPLOYMENT.md](DEPLOYMENT.md).

## Tile URL Format

```text
/{grid_method}/{zoom}/{x}/{y}.jpg
```

Where:

- `grid_method`: `min`, `max`, `stdev`, `mean`, `idw`, or `count`
- `zoom`: Zoom level (currently 18-19)
- `x`, `y`: Tile coordinates

Example: `/idw/18/77050/12321.jpg`

## Grid Methods

The main focus is on the `min` method, which reveals ground features hidden by vegetation that aren't visible in the standard hillshade.  The other supported methods have some use, too, though:

- **`min`**: Lowest elevation in each grid cell (ground level or buildings hidden by vegetation)
- **`max`**: Highest elevation in each grid cell (buildings not covered by vegetation)
- **`stdev`**: Elevation standard deviation in each grid cell (vertical features shown as bright lines)
- **`mean`**: Average elevation in each grid cell
- **`idw`**: Inverse Distance Weighted interpolation
- **`count`**: Number of LIDAR points in each grid cell

Examples of each for the Statue of Liberty:

| Grid Method | Example Tile | Description |
|-------------|--------------|--------------|
| `min` | ![min](https://dwd5050r2ul4y.cloudfront.net/min/18/77154/98583.jpg) | Shows the base of the statue and the flat ground under the trees, and the indentations from the colonnade level on the pedestal. |
| `max` | ![max](https://dwd5050r2ul4y.cloudfront.net/max/18/77154/98583.jpg) | Shows the treetops and the arms and head of the statue, and top of the pedestal. |
| `stdev` | ![stdev](https://dwd5050r2ul4y.cloudfront.net/stdev/18/77154/98583.jpg) | Shows vertical edges of building as white lines, flat ground as gray. |
| `mean` | ![mean](https://dwd5050r2ul4y.cloudfront.net/mean/18/77154/98583.jpg) | Not super useful, but shows some features from both `min` and `max`. |
| `idw` | ![idw](https://dwd5050r2ul4y.cloudfront.net/idw/18/77154/98583.jpg) | Essentially the same as `mean` |
| `count` | ![count](https://dwd5050r2ul4y.cloudfront.net/count/18/77154/98583.jpg) | Shows where the LIDAR scans ended |

## Tile Metadata

Tiles include EXIF metadata with: server image git commit hash, datasets used to create the tile, point density, elevation statistics, timestamp of tile generation

## Coordinate System

Tiles are generated in **EPSG:3857 (Web Mercator / Pseudo-Mercator)** projection, which is the standard coordinate system used by OpenStreetMap, Google Maps, Bing Maps, etc.

## Technologies Used

- **Python**: Core processing logic
- **PDAL**: Point cloud data processing
- **GDAL**: Geospatial data handling
- **GeoPandas**: Geographic data manipulation
- **Matplotlib**: Image generation
- **AWS Lambda**: Serverless compute
- **Docker**: Container deployment
- **S3**: Tile caching
- **CloudFront**: Content delivery

## Development

### Prerequisites

- Docker Desktop
- AWS CLI (configured with credentials)

### File Structure

```text
├── lidar_tile_generator.py  # Main Lambda function
├── local_tile_server.py     # Local Flask server for live iD testing
├── Dockerfile                # Container definition
├── docker-compose.yml        # Interactive shell setup
├── environment.yml           # Conda environment dependencies
├── test_lambda_local.py     # Lambda testing script
├── LOCAL_TESTING.md         # Detailed local testing guide
└── DEPLOYMENT.md            # Detailed deployment guide
```

## Configuration

### Environment Variables

- `S3_BUCKET_NAME`: S3 bucket for tile caching
- `CLOUDFRONT_DOMAIN`: CloudFront distribution domain for no-data tile redirects
- `GDAL_DATA`: GDAL data path (set automatically in container)
- `PROJ_LIB`: PROJ library path (set automatically in container)

### Lambda Settings

- **Memory**: 10240 MB (maximum for better performance)
- **Timeout**: 900 seconds (15 minutes)

## No-Data Handling

When a tile is requested for an area without LIDAR data (e.g., ocean areas, regions outside USGS 3DEP coverage), the Lambda function returns a 302 redirect to a static `no_data.jpg` tile served via CloudFront. This approach:

- **Efficient**: Avoids generating empty tiles and prevents map viewers from trying other zoom levels
- **User-friendly**: Provides clear visual indication of no data
- **Cached**: The no-data tile is served directly from CloudFront CDN
- **Consistent**: Same response for all areas without LIDAR coverage
- **Storage efficient**: Single no-data tile shared across all areas without coverage

The `no_data.jpg` tile should be uploaded to the S3 bucket root and will be automatically served via CloudFront when no LIDAR data is available for a requested tile. The 302 redirect ensures that map viewers (like iD Editor) will display the no-data tile instead of trying to fetch tiles from other zoom levels.

## Limitations

- **Zoom levels**: Currently limited to 18-19 (high detail)
- **Data availability**: Depends on USGS 3DEP coverage

## Contributing

1. Fork the repository
2. Create a feature branch
3. Make your changes
4. Test locally (see [LOCAL_TESTING.md](LOCAL_TESTING.md))
5. Submit a pull request

## Attribution

This project is based on the [OpenTopography 3DEP Workflows repository](https://github.com/OpenTopography/OT_3DEP_Workflows).

- Speed, C., Beckley, M., [Crosby, C.](https://orcid.org/0000-0003-2522-4193), & [Nandigam, V.](https://orcid.org/0000-0003-0928-9851) (2022). Reproducible scientific workflows for accessing, processing, and visualizing USGS 3DEP lidar data (Version 1.0.0) [Computer software]. <https://github.com/opentopography/OT_3DEP_Workflows>

The `01_3dep_generate_dem_user_aoi.py` file was saved from the Jupyter notebook [`01_3DEP_Generate_DEM_User_AOI.ipynb`](https://github.com/OpenTopography/OT_3DEP_Workflows/blob/main/notebooks/01_3DEP_Generate_DEM_User_AOI.ipynb) from the original repository (commit 8f2d9bfa91fd582d95bdb30daa5ffbe460900782).

## Acknowledgments

- [USGS 3DEP program](https://www.usgs.gov/3d-elevation-program) for LIDAR data
- [PDAL community](https://pdal.io/) for point cloud processing tools

## License

This project is derived from the above notebook and is therefore also licensed under the GPLv3.  See [LICENSE.txt](LICENSE.txt).
