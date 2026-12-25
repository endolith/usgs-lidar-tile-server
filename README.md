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

```powershell
Invoke-WebRequest -OutFile "$env:USERPROFILE\.aws-lambda-rie\aws-lambda-rie" https://github.com/aws/aws-lambda-runtime-interface-emulator/releases/latest/download/aws-lambda-rie
```

#### Step 2: Build and test

```powershell
$env:S3_BUCKET_NAME = "your-test-bucket"
docker build -t lidar-tile-generator .
docker run -d -v "$env:USERPROFILE\.aws-lambda-rie:/aws-lambda" -v "$env:USERPROFILE\.aws:/root/.aws" -p 9000:8080 --entrypoint /aws-lambda/aws-lambda-rie -e CLOUDFRONT_DOMAIN=your-cloudfront-domain.cloudfront.net -e AWS_LAMBDA_FUNCTION_NAME=test -e S3_BUCKET_NAME="$env:S3_BUCKET_NAME" lidar-tile-generator conda run -n lidar python -m awslambdaric lidar_tile_generator.lambda_handler
python test_lambda_local.py
```

For detailed local testing instructions, see [LOCAL_TESTING.md](LOCAL_TESTING.md)

### Deployment

```bash
docker build -t lidar-tile-generator .
docker tag lidar-tile-generator:latest YOUR_ACCOUNT.dkr.ecr.REGION.amazonaws.com/lidar-tile-generator:latest
docker push YOUR_ACCOUNT.dkr.ecr.REGION.amazonaws.com/lidar-tile-generator:latest
```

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
├── vertical_index.json       # Vertical datum/unit of every 3DEP dataset (local)
├── build_vertical_index.py   # Builds a vertical index from a survey
├── survey_vertical_crs.py    # Surveys EPT metadata for each dataset's datum
├── download_proj_grids.py    # Fetches the PROJ geoid/VERTCON grid files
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
- `PROJ_LIB`: PROJ library path (set automatically in container); used as the grid search path only when `PROJ_DATA` is unset
- `PROJ_DATA`: PROJ data directory containing `proj.db` and the height-conversion grids; usually the environment's `share/proj` directory. For a separate grid directory, copy `proj.db` into it as well. If you use a path-separated list, put a directory containing `proj.db` first. When nonempty it takes precedence over `PROJ_LIB`. Setting it to an empty value suppresses `PROJ_LIB`, and startup treats that as an unconfigured PROJ directory rather than falling back.
- `VERTICAL_INDEX_SURVEY_TIMEOUT_SECONDS`: optional positive deadline in seconds for the cold-start EPT metadata survey (default `30`). Unfinished survey rows become failed rows so known-baseline fallback can run; invalid values fail startup.

### Vertical Datums

The 3DEP surveys measure heights from different zero points (NAVD88, NGVD29, local tidal datums, or the ellipsoid) and, in the original LAS files, sometimes in feet. The EPT point clouds this server reads always store the heights in metres, but the *datum* is still different from dataset to dataset.

The vertical index records the datum of every 3DEP dataset. Local development reads the bundled `vertical_index.json`; in Lambda, cold initialization loads `cache/vertical_index.json` from S3 when it is less than 24 hours old. If the S3 copy is missing, stale, or invalid, Lambda surveys the EPT metadata for every loaded dataset within the overall `VERTICAL_INDEX_SURVEY_TIMEOUT_SECONDS` deadline (default 30 seconds; unfinished rows become failed rows so the known-baseline fallback below can still serve), rebuilds and validates the index, then uploads it to S3. Rebuilds combine the prior S3 catalog (even when stale) with the bundled index, keeping known S3 records authoritative and using known bundled records where S3 has no known mapping; a partial survey keeps existing records for omitted datasets; the builder replaces the catalog atomically so a failed write does not truncate it. Conditional uploads prevent an older worker from overwriting a catalog published while it was surveying; on a conditional conflict the worker reloads and validates the accepted S3 catalog if it is fresh, failing startup if it cannot be read, and withholds shared tile publication if the existing object is stale. Before writing a shared tile, a warm worker checks the S3 catalog ETag against the catalog it loaded; if another worker refreshed the catalog, it withholds that tile (generated under the old mapping) with `Cache-Control: no-store` and reloads the accepted catalog so later requests use it. After any upload failure, the worker reads S3 back and adopts the catalog it finds only when it is fresh and valid; otherwise it logs a warning and uses the in-memory rebuild. An S3 object that cannot be read or validated is left untouched while the local rebuild serves without publishing shared tiles; automatic refresh cannot repair that state, so an operator must fence workers and install a valid catalog (restore and verify a prior version if one exists, or remove the invalid object so a later cold start can survey and publish a replacement). Automatic rebuilds distinguish a successful metadata download from a verified datum: a metadata response with no usable vertical WKT is not treated as a successful survey result. Such an unverified row can preserve an established known (`assume: false`) baseline record, but it cannot mint a new assumed NAVD88 mapping or upload/accept a fresh catalog for a dataset without a known baseline; rebuilds treat only `assume: false` records as known baselines, so startup fails instead. Operators who need to recover an unverified runtime dataset must install a curated catalog using the deployment bootstrap procedure. Whenever startup serves a rebuilt catalog that S3 did not accept (the failed-survey fallback, an upload failure whose readback did not yield a fresh valid catalog, or an unreadable S3 object), the worker still answers requests but withholds saving canonical tiles to S3 and marks responses uncached, so it cannot publish renditions that differ from workers using the accepted catalog. Locally cached point clouds and rendered tiles record the fingerprint of the vertical index that produced them and are discarded before reuse when that identity is missing or differs, so a later accepted worker cannot publish a rendition generated from a different catalog. If an unverified point cloud cannot be removed, or preparing or refreshing the point-cloud cache fails, it is left unused while the DSM renders directly from EPT; a stale rendered tile is never served and is rebuilt before replacement. Failed survey rows never publish a degraded catalog: if the existing baseline has known mappings for those datasets, a catalog rebuilt from successful rows and that baseline is served without refreshing S3, otherwise startup fails. Warm Lambda invocations reuse the in-memory index for tile generation but verify its S3 catalog ETag at shared-tile publication time; an unverifiable or changed catalog fences publication until the accepted catalog is reloaded. The survey reads each dataset's EPT metadata rather than the USGS WESM or NOAA USIEI inventories, because those describe projects and sometimes disagree with the per-file vertical CRS. The bundled `vertical_index.json` is a snapshot: when USGS adds datasets or changes a dataset's datum metadata, regenerate it with `build_vertical_index.py` (and rebuild the Docker image if you use one). Datasets missing from the snapshot are assumed to be NAVD88 metres and are logged per tile.

Before building a tile, the generator converts every source in that tile to a single datum: NAVD88 metres (`EPSG:5703`) on the US mainland and Alaska, or the local tidal datum in US territories (for example NMVD03 for the Northern Marianas). This removes the constant offset between surveys measured from different datums, reducing datum-related steps and spikes where overlapping surveys meet (issue #63). Each dataset uses one representative datum, though: when a single dataset mixes datums across its files, points measured in a different datum get no separate correction and a seam can remain. If one source has no real (non-ballpark) vertical transformation to the tile's target datum, such as a dataset labeled NAVD88 in a Puerto Rico tile targeting PRVD02, the generator skips that source with a per-tile warning and renders the remaining sources. If no source can convert to a territorial datum, the generator retries in NAVD88 metres (`EPSG:5703`) and renders the sources that can convert there; generation fails if no source can convert to that fallback either. If no source can reach either standard datum, a final fallback converts ellipsoidal and EGM2008 sources that can transform through `EPSG:4979` to global EGM2008 heights (`EPSG:3857+3855`, using `us_nga_egm08_25.tif`); this is what lets the northern CNMI ellipsoidal-only tiles render where the local NMVD03 geoid grid has no coverage (about a -46.7 m geoid correction at 18.1°N, 145.8°E). The fallback is used only when no source can reach the standard target, keeps one datum per tile, and labels the tile EGM2008 (not NMVD03 or NAVD88) in logs and EXIF. Generation still fails if no source can convert to EGM2008 either. At the boundary with standard-datum tiles the two geoid models differ, leaving a vertical step at the tile edge; visibly marking EGM2008-fallback seams is tracked separately in #124.

The conversion uses PROJ geoid, EGM2008 and VERTCON grid models. Those grids are downloaded at image build time by `download_proj_grids.py` (about 110 MB) and **must** be present at runtime alongside PROJ's `proj.db`; the image places them in the environment's `share/proj` directory. If a grid is missing PROJ silently leaves the height unchanged, so startup fails with an error when `proj.db` or any required grid file is absent from the resolved PROJ directories. An explicitly empty `PROJ_DATA` is treated as no configured grid directory (PROJ ignores `PROJ_LIB` when `PROJ_DATA` is set) and fails the same way. Only when neither variable is set and pyproj raises while finding its default data directory does the check log a warning and continue; per-tile warnings also identify datasets whose datum is assumed rather than looked up.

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
