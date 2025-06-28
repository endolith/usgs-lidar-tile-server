# Local Testing Guide

## Prerequisites

1. **Docker Desktop** - Download and install from [docker.com](https://www.docker.com/products/docker-desktop/)
2. **Git** - To clone/download the project
3. **AWS CLI** (optional) - For S3 testing

## Quick Start

### Option 1: Test with Container (Recommended)

```bash
# Run the test script in the container
docker-compose run test
```

### Option 2: Interactive Shell

```bash
# Get an interactive shell in the container
docker-compose run shell

# Inside the container, you can:
python test_local.py
```

## What the Test Does

The local test will:

1. **Create directories** - Sets up tiles/dsms/pointclouds folders for local development
2. **Download 3DEP data** - Fetches and caches USGS 3DEP dataset polygons
3. **Test tile generation** - Generates sample tiles using multiple grid methods
4. **Save test images** - Creates `test_tile_*.jpg` files you can view
5. **Verify dependencies** - Confirms PDAL, GDAL, and other geospatial libraries work

**What this test verifies:**

- ✅ Core tile generation logic works
- ✅ Multiple grid methods (min, max, idw)
- ✅ Geospatial dependencies (PDAL, GDAL) are installed
- ✅ LIDAR data download and processing
- ✅ Saves test tiles to local filesystem for inspection

**What this test does NOT verify:**

- ❌ AWS Lambda HTTP handler
- ❌ S3 integration and caching
- ❌ CloudFront/API Gateway integration
- ❌ Production deployment behavior

This test verifies the core functionality works in a container environment similar to Lambda, but uses local file storage instead of S3.

## Expected Output

```text
📁 Creating directories...
   Created: tiles
   Created: dsms
   Created: pointclouds

Requesting, loading, and projecting 3DEP dataset polygons...
Creating dataframe...
Projecting boundaries...
Saving 3DEP dataset information to cache...
Done. 3DEP polygons downloaded and projected to Web Mercator (EPSG:3857)

🧪 Testing tile generation with multiple grid methods...
==================================================
NOTE: You may see PDAL warnings about 'draco' plugin not found.
These warnings are harmless - draco is an optional compression
plugin that PDAL can use but isn't required for our tile generation.

📋 Test 1: min/18/77030/97566
Tile 18/77030/97566 center: 41.740066, -74.214706
18/77030/97566: Checking for existing tile: ./min/18/77030/97566.jpg
18/77030/97566: No existing tile, fetching LIDAR data
18/77030/97566: Found intersecting dataset: NY_SE4County_1_A22 with 61,830,960,605 points
18/77030/97566: Found intersecting dataset: USGS_LPC_NY_Sandy_Ul_Du_Or_2013_LAS_2016 with 99,654,782,427 points
18/77030/97566: Using full resolution with approximately 1,000,000 points.
18/77030/97566: Fetching point cloud data from AWS and saving as: ./pointclouds/18/77030/97566.laz
18/77030/97566: Executing pointcloud pipeline
18/77030/97566: Done with point cloud pipeline
18/77030/97566: Executing DSM pipeline
18/77030/97566: Done with DSM pipeline
18/77030/97566: Processing image
DSM stats - Min: -13.08, Median: -0.00, Max: 13.12, Max deviation: 13.12
18/77030/97566: DSM data shape: (307, 307)
18/77030/97566: Tile saved as ./min/18/77030/97566.jpg
   ✅ Success! Generated 11210 bytes
   Content-Type: image/jpeg
   Status Code: 200
   💾 Saved: test_tile_min_18_77030_97566.jpg

📋 Test 2: idw/18/77028/97566
Tile 18/77028/97566 center: 41.740066, -74.217453
18/77028/97566: Checking for existing tile: ./idw/18/77028/97566.jpg
18/77028/97566: No existing tile, fetching LIDAR data
…
18/77028/97566: DSM data shape: (306, 307)
18/77028/97566: Tile saved as ./idw/18/77028/97566.jpg
   ✅ Success! Generated 37817 bytes
   Content-Type: image/jpeg
   Status Code: 200
   💾 Saved: test_tile_idw_18_77028_97566.jpg

📋 Test 3: max/18/77029/97566
Tile 18/77029/97566 center: 41.740066, -74.216080
18/77029/97566: Checking for existing tile: ./max/18/77029/97566.jpg
…
18/77029/97566: Tile saved as ./max/18/77029/97566.jpg
   ✅ Success! Generated 31775 bytes
   Content-Type: image/jpeg
   Status Code: 200
   💾 Saved: test_tile_max_18_77029_97566.jpg

🏁 Testing complete!
Check the generated test_tile_*.jpg files to see the results.

==================================================
💡 What this test verified:
✅ Core tile generation functionality works
✅ Multiple grid methods (min, max, idw) function correctly
✅ Geospatial dependencies (PDAL, GDAL) are installed
✅ LIDAR data can be downloaded and processed

💡 What this test did NOT verify:
❌ AWS Lambda HTTP handler
❌ S3 integration and caching
❌ CloudFront/API Gateway integration
❌ Production deployment behavior

💡 Next steps:
1. Deploy to AWS Lambda: Follow DEPLOYMENT.md
2. Test with real coordinates: Update test parameters above
3. Interactive debugging: docker-compose run shell

(PDAL Error) Can't load library libpdal_plugin_reader_draco.so
```

## Container Architecture

```text
┌─────────────────────────────────────────────────────────────┐
│                    Your Local Machine                       │
├─────────────────────────────────────────────────────────────┤
│  ┌─────────────────┐    ┌─────────────────┐                │
│  │   Docker Compose│    │   Container     │                │
│  │   run test      │───►│   Environment   │                │
│  └─────────────────┘    └─────────────────┘                │
│                                   │                        │
│                                   ▼                        │
│                          ┌─────────────────┐                │
│                          │  test_local.py  │                │
│                          │  (Python)       │                │
│                          └─────────────────┘                │
│                                   │                        │
│                                   ▼                        │
│                          ┌─────────────────┐                │
│                          │  generate_tile  │                │
│                          │  Function       │                │
│                          └─────────────────┘                │
│                                   │                        │
│                                   ▼                        │
│                          ┌─────────────────┐                │
│                          │  test_tile_*.jpg│                │
│                          │  (Output Files) │                │
│                          └─────────────────┘                │
└─────────────────────────────────────────────────────────────┘
```

## Troubleshooting

### Container Issues

- Make sure Docker Desktop is running
- Try `docker system prune` if you run out of space
- Check Docker Desktop settings for memory allocation (recommend 4GB+)

### Build Issues

- The first build will take 10-20 minutes (downloading base images)
- Subsequent builds will be faster
- Check Docker logs: `docker-compose logs test`

### PDAL Warnings

You may see warnings like:

```
(PDAL Error) Can't load library libpdal_plugin_reader_draco.so
```

**These warnings are harmless** - draco is an optional compression plugin that PDAL can use but isn't required for our tile generation. The test script will print an explanation before these warnings appear.

### Import Issues

If you get import errors:

```bash
# Make sure you're in the right directory
cd "LIDAR tile server"

# Try the interactive shell for debugging
docker-compose run shell
```

## Development Workflow

1. **Test locally**: `docker-compose run test`
2. **Edit code**: Modify `lidar_dsm_tile_server.py`
3. **Rebuild**: `docker-compose build test` (if needed)
4. **Test again**: `docker-compose run test`
5. **Debug**: `docker-compose run shell` for interactive debugging

## Files Created

- `test_tile_*.jpg` - Generated test tiles
- `tiles/`, `dsms/`, `pointclouds/` - Local development directories
- Docker images (can be cleaned up with `docker system prune`)

## Next Steps

If local testing works:

1. **Deploy to AWS** - Follow `DEPLOYMENT.md`
2. **Test with real coordinates** - Update `test_local.py` with your areas
3. **Optimize performance** - Adjust memory/timeout settings

## Advantages of Container Approach

- ✅ **Identical environment**: Local = Production
- ✅ **Simple testing**: Just `docker-compose run test`
- ✅ **Easy debugging**: Interactive shell available
