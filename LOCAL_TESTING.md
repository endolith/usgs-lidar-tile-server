# Local Testing with Container Approach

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

1. **Create directories** - Sets up tiles/dsms/pointclouds folders
2. **Test tile generation** - Generates sample tiles using your coordinates
3. **Save test images** - Creates `test_tile_*.jpg` files you can view
4. **Test multiple methods** - Tests different grid methods (min, max, idw)

## Expected Output

```text
📁 Creating directories...
   Created: tiles
   Created: dsms
   Created: pointclouds

🧪 Testing direct function call...
==================================================
NOTE: You may see PDAL warnings about 'draco' plugin not found.
These warnings are harmless - draco is an optional compression
plugin that PDAL can use but isn't required for our tile generation.

Generating tile: min/18/77030/97566
✅ Success! Generated tile with 12345 bytes
   Content-Type: image/jpeg
   Status Code: 200
   Saved tile as: test_tile_min_18_77030_97566.jpg

==================================================
🧪 Testing multiple tile generation methods...
==================================================

📋 Test 1: idw/18/77028/97566
   ✅ Success! Generated 12345 bytes
   💾 Saved: test_tile_idw_18_77028_97566.jpg

📋 Test 2: max/18/77029/97566
   ✅ Success! Generated 12345 bytes
   💾 Saved: test_tile_max_18_77029_97566.jpg

🏁 Testing complete!
Check the generated test_tile_*.jpg files to see the results.

==================================================
💡 Next steps:
1. Deploy to AWS Lambda: Follow DEPLOYMENT.md
2. Test with real coordinates: Update test parameters above
3. Interactive debugging: docker-compose run shell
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
- ✅ **No build complexity**: No package extraction needed
- ✅ **Pre-built libraries**: GDAL, PDAL, etc. included
- ✅ **Direct function testing**: No HTTP complexity

## Important Notes

- **Container-only testing**: All testing is done inside the Docker container to ensure consistency with the Lambda environment
- **No local Python dependencies**: You don't need to install Python, conda, or any geospatial libraries locally
- **Draco warnings**: The test script will print an explanation before PDAL warnings appear
