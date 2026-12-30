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

```bash
docker build -t lidar-tile-generator .
docker run -d -v "$env:USERPROFILE\.aws-lambda-rie:/aws-lambda" -v "$env:USERPROFILE\.aws:/root/.aws" -p 9000:8080 --entrypoint /aws-lambda/aws-lambda-rie lidar-tile-generator conda run -n lidar python -m awslambdaric lidar_tile_generator.lambda_handler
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
- Python 3.8 or newer on `PATH` as `python3` (for the local secret-scanning commit hook)
- Git 2.36 or newer (the local secret-scanning hook installer uses `git worktree list --porcelain -z`)

### Secret scanning

A commit hook blocks credentials from being committed locally, before they are pushed to GitHub where they would already be public. Install it once per clone from a checkout you trust:

```sh
python3 scripts/install_git_hook.py
```

The installer copies the scanner into the repository's Git directory, so switching branches cannot remove the hook and later edits in the checkout do not replace the installed scanner. It preserves existing executable hooks from the prior hooks directory, running their `pre-commit` before the scanner and delegating the other hooks, and records the previous setting so `python3 scripts/install_git_hook.py --restore` can undo the installation. Delegated hooks still run from the prior hooks directory, while Git now reports the managed directory for `core.hooksPath`, including a `--local` lookup; other files from the prior hooks directory, including policy files that share the scanner's or installer's state-file names, are mirrored beside the wrappers (symbolically linked on POSIX and copied on Windows) so helper lookups through Git's hooks path keep working. Windows copies rebase relative symlinks that escape the prior hooks directory to their original targets, preserve directory-link types, and refuse mirror sources that overlap the managed directory. Each wrapper refreshes those mirrors from the prior directory when a prior hook is about to run (`pre-commit` also refreshes before the scanner), so a helper added by the hook manager later becomes available without reinstalling. The scanner runs with `python3 -I`, so modules beside it cannot shadow the standard library. The `push-to-checkout` wrapper is always installed: it delegates to an existing prior hook when present and otherwise performs Git's default `receive.denyCurrentBranch=updateInstead` worktree update, so removing a prior hook later keeps that behavior. The `pre-commit` wrapper reads the scanner into memory before running the prior hook, so restoring the installation during an in-progress commit cannot remove the scanner that commit still needs. Re-run the installer after pulling changes to refresh the scanner; replacements are staged before any live hook changes, and overlapping install/restore commands are serialized. Updates to `core.hooksPath` hold Git's config lock, so another Git configuration write cannot race the change; after taking the lock, a fresh check confirms the hooks policy has not changed before the replacements and configuration are activated. Restore also holds the lock while it checks the restored policy and removes managed hook files, then checks the policy and every linked worktree again after cleanup. If an interrupted Git process leaves the reported `config.lock` behind, installation reports that the update was not activated and leaves the configuration unchanged; after confirming no Git process is still using the repository, remove `config.lock` and retry. The managed directory wraps only Git's standard hook names, including `push-to-checkout` and others whose absence preserves Git's default behavior; this lets a hook manager enable another standard hook there on the next commit without reinstalling. Other files in the prior hooks directory, including executable helpers sourced by a hook, stay mirrored rather than being wrapped. The installer requires an absolute `core.hooksPath`, refuses worktree- or command-scoped overrides in the selected worktree, linked worktrees with a different effective hooks directory (including worktree overrides or global branch-conditional includes), inaccessible linked worktrees while worktree configuration is enabled, conditional includes in local or worktree configuration that could change the hooks path on another branch, unsupported `%(prefix)` include interpolation, and helper names that alias standard hooks on case-insensitive filesystems, refuses a symlinked installation state directory, and verifies Git selects the managed directory before reporting success. If activation fails because a later unconditional include keeps another path effective, it restores the direct local value it replaced. Malformed ownership metadata is rejected before install, restore, or wrapper synchronization removes anything. The installer also refuses multiple local `core.hooksPath` values rather than dropping earlier entries during restore. `--restore` only proceeds while the managed directory is still selected, or when configuration already matches the recorded pre-install state from an interrupted cleanup; it will not overwrite a later hooks configuration, and retrying after an interruption finishes removing leftover managed files. If a branch switch removes `scripts/install_git_hook.py`, restore from the installed copy instead:

```sh
python3 -I "$(git rev-parse --git-common-dir)/secret-scan-state/install_git_hook.py" --restore
```

`scripts/check_secrets.py` runs on the staged diff and refuses the commit if it finds an obvious credential (AWS key ID, PEM/OpenSSH/OpenPGP private key, GitHub/Slack/Google/Stripe token). A value that exactly matches a documented placeholder (e.g. AWS's `AKIAIOSFODNN7EXAMPLE`) is ignored; for any other placeholder commit with `CHECK_SECRETS_ALLOW=1`, which skips only this scanner so prior `pre-commit` and `commit-msg` hooks still run. It scans only what you are about to commit, not existing history, and reads the staged bytes directly (textconv, external diff drivers, `diff.relative`, and `-diff` attributes are disabled, and renames are scanned as add/delete) so configured Git behavior cannot mask a key.

### File Structure

```text
├── lidar_tile_generator.py  # Main Lambda function
├── local_tile_server.py     # Local Flask server for live iD testing
├── Dockerfile                # Container definition
├── docker-compose.yml        # Interactive shell setup
├── environment.yml           # Conda environment dependencies
├── test_lambda_local.py     # Lambda testing script
├── scripts/check_secrets.py # Staged-diff credential scanner
├── scripts/install_git_hook.py # Hook installer and restorer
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
