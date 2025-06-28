# usgs-lidar-tile-server

Python-based slippy map tile server that downloads and processes USGS 3DEP LIDAR point clouds into DEMs (DSM) and generates tiles. Intended to reveal hidden terrain features (building edges, cliffs) under vegetation in OpenStreetMap iD Editor.

## Features

- 🗺️ **Web mapping tiles**: 256x256 JPG tiles in standard web mapping format
- 🌍 **USGS 3DEP data**: Access to high-quality LIDAR point cloud data
- 🚀 **Serverless**: AWS Lambda with automatic scaling
- 🐳 **Container-based**: Simple deployment using Docker containers
- 📊 **Multiple methods**: Support for min, max, mean, and IDW gridding
- 💾 **S3 caching**: Tiles cached in S3 for fast subsequent access

## Quick Start

### Local Testing

```bash
# Test tile generation inside the container
docker-compose run test
```

This will build the container and run a test that generates sample tiles to verify everything works correctly.

**What this test DOES:**

- ✅ Verifies core tile generation logic works
- ✅ Tests multiple grid methods (min, max, idw)
- ✅ Confirms geospatial dependencies (PDAL, GDAL) are installed
- ✅ Tests LIDAR data download and processing
- ✅ Saves test tiles to local filesystem for inspection

**What this test does NOT do:**

- ❌ Test AWS Lambda HTTP handler
- ❌ Test S3 integration and caching
- ❌ Test CloudFront/API Gateway integration
- ❌ Test production deployment behavior

This test verifies the core functionality works in a container environment similar to Lambda, but uses local file storage instead of S3.

### Deployment

```bash
# Build and push to ECR
docker build -t lidar-tile-server .
docker tag lidar-tile-server:latest YOUR_ACCOUNT.dkr.ecr.REGION.amazonaws.com/lidar-tile-server:latest
docker push YOUR_ACCOUNT.dkr.ecr.REGION.amazonaws.com/lidar-tile-server:latest

# Create Lambda function
aws lambda create-function \
  --function-name lidar-tile-server \
  --package-type Image \
  --code ImageUri=YOUR_ACCOUNT.dkr.ecr.REGION.amazonaws.com/lidar-tile-server:latest \
  --role arn:aws:iam::YOUR_ACCOUNT:role/lambda-execution-role \
  --timeout 900 \
  --memory-size 3008
```

## Architecture

```text
┌─────────────────┐    ┌─────────────────┐    ┌─────────────────┐
│   Web Client    │    │   CloudFront    │    │   S3 Bucket     │
│   (iD, QGIS)    │◄──►│   (CDN)         │◄──►│   (Tile Cache)  │
└─────────────────┘    └─────────────────┘    └─────────────────┘
                                │
                                ▼
                       ┌─────────────────┐
                       │   API Gateway   │
                       │   (REST API)    │
                       └─────────────────┘
                                │
                                ▼
                       ┌─────────────────┐
                       │   AWS Lambda    │
                       │   (Container)   │
                       └─────────────────┘
                                │
                                ▼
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

- `grid_method`: `min`, `max`, `mean`, or `idw`
- `zoom`: Zoom level (currently 18-19)
- `x`, `y`: Tile coordinates

Example: `/idw/18/77050/12321.jpg`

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
- AWS CLI (for deployment)

### Local Development

```bash
# Test tile generation
docker-compose up test

# Get interactive shell for debugging
docker-compose run shell
```

### File Structure

```text
├── lidar_dsm_tile_server.py  # Main Lambda function
├── Dockerfile                # Container definition
├── docker-compose.yml        # Local development setup
├── environment.yml           # Conda environment dependencies
├── test_local.py            # Local testing script
├── dsms/                    # Generated DSMs (gitignored)
├── pointclouds/             # Downloaded point clouds (gitignored)
└── docs/                    # Documentation
    ├── DEPLOYMENT.md        # Deployment guide
    └── LOCAL_TESTING.md     # Local testing guide
```

## Configuration

### Environment Variables

- `S3_BUCKET_NAME`: S3 bucket for tile caching
- `GDAL_DATA`: GDAL data path (set automatically in container)
- `PROJ_LIB`: PROJ library path (set automatically in container)

### Lambda Settings

- **Memory**: 3008 MB (maximum for better performance)
- **Timeout**: 900 seconds (15 minutes)

## Limitations

- **Zoom levels**: Currently limited to 18-19 (high detail)
- **Data availability**: Depends on USGS 3DEP coverage

## Contributing

1. Fork the repository
2. Create a feature branch
3. Make your changes
4. Test locally with `docker-compose run test`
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
