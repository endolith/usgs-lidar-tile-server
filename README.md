# usgs-lidar-tile-generator

Python-based AWS Lambda function and server configuration that downloads USGS 3DEP LIDAR point clouds, processes them into Digital Surface Model (DSM) rasters, and generates [slippy map](https://en.wikipedia.org/wiki/Tiled_web_map) tiles. Intended to reveal terrain features (buildings, cliffs) that would otherwise be hidden under vegetation, in OpenStreetMap iD Editor.

## Features

- **Web mapping tiles**: 256x256 JPG tiles in standard web mapping format
- **USGS 3DEP data**: Processes raw LIDAR point cloud data
  - **Multiple gridding methods**: min, max, mean, IDW, count, stdev
  - **EXIF metadata**: Dataset information and elevation statistics embedded in tiles
- **Serverless**: AWS Lambda with automatic scaling
  - **Container-based**: Docker deployment
- **S3 caching**: Tiles cached for subsequent access
- **No-data handling**: Redirects to explanatory tile for areas without LIDAR data

## Disclaimer

Geospatial stuff and web stuff are not my area of expertise, and this was written with a lot of help from AI.  I just wanted it to exist and couldn't find anything that already did what I want.

## Quick Start

### Local Testing

**Step 1: Install RIE locally**

```powershell
Invoke-WebRequest -OutFile "$env:USERPROFILE\.aws-lambda-rie\aws-lambda-rie" https://github.com/aws/aws-lambda-runtime-interface-emulator/releases/latest/download/aws-lambda-rie
```

**Step 2: Build and test**

```bash
docker build -t lidar-tile-generator .
docker run -d -v "$env:USERPROFILE\.aws-lambda-rie:/aws-lambda" -v "$env:USERPROFILE\.aws:/root/.aws" -p 9000:8080 --entrypoint /aws-lambda/aws-lambda-rie lidar-tile-generator conda run -n lidar python -m awslambdaric lidar_tile_generator.lambda_handler
python test_lambda_local.py
```

**For detailed local testing instructions, see [LOCAL_TESTING.md](LOCAL_TESTING.md)**

### Deployment

```bash
docker build -t lidar-tile-generator .
docker tag lidar-tile-generator:latest YOUR_ACCOUNT.dkr.ecr.REGION.amazonaws.com/lidar-tile-generator:latest
docker push YOUR_ACCOUNT.dkr.ecr.REGION.amazonaws.com/lidar-tile-generator:latest
```

**For detailed deployment instructions, see [DEPLOYMENT.md](DEPLOYMENT.md)**

## Architecture

```text
┌─────────────────┐    ┌─────────────────┐    ┌─────────────────┐
│   Web Client    │    │   CloudFront    │    │   S3 Bucket     │
│   (iD, QGIS)    │ ↔  │   (CDN)         │ ↔  │   (Tile Cache)  │
└─────────────────┘    └─────────────────┘    └─────────────────┘
                                ↕
                       ┌─────────────────┐
                       │   API Gateway   │
                       │   (REST API)    │
                       └─────────────────┘
                                ↕
                       ┌─────────────────┐
                       │   AWS Lambda    │
                       │   (Zoom level   |
                       |   authorizer)   │
                       └─────────────────┘
                                ↕
                       ┌─────────────────┐
                       │   AWS Lambda    │
                       │   (Container)   │
                       └─────────────────┘
                                ↑
                       ┌─────────────────┐
                       │   USGS 3DEP     │
                       │   (LIDAR Data)  │
                       └─────────────────┘
```

## Tile URL Format

```text
/{grid_method}/{zoom}/{x}/{y}.jpg
```

Where:

- `grid_method`: `min`, `max`, `mean`, `idw`, `count`, or `stdev`
- `zoom`: Zoom level (currently 18-19)
- `x`, `y`: Tile coordinates

Example: `/idw/18/77050/12321.jpg`

## Tile Metadata

Tiles include EXIF metadata with: server image git commit hash, datasets used to create the tile, point density, elevation statistics, timestamp of tile generation

## Grid Methods

- **`min`**: Lowest elevation in each grid cell (ground level or buildings hidden by vegetation)
- **`max`**: Highest elevation in each grid cell (buildings not covered by vegetation)
- **`mean`**: Average elevation in each grid cell
- **`idw`**: Inverse Distance Weighted interpolation
- **`count`**: Number of LIDAR points in each grid cell
- **`stdev`**: Elevation standard deviation in each grid cell (vertical features shown as bright lines)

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

- **Memory**: 3008 MB (maximum for better performance)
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
