import os
import pickle
import shutil
import sys
import tempfile
from pathlib import Path

import geopandas as gpd
import pytest
from shapely.geometry import box


def find_proj_db(data_dir):
    """Return proj.db from the first existing directory in a PROJ data path."""
    for directory in data_dir.split(os.pathsep):
        if not directory:
            continue
        candidate = Path(directory) / "proj.db"
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(
        f"proj.db not found in PROJ data path: {data_dir}")


@pytest.fixture(scope="session")
def generator():
    """Import lidar_tile_generator without network/AWS access.

    The module builds or loads 3dep_cache.pkl at import time and creates an S3
    client from the environment. A tiny synthetic cache plus dummy credentials
    keeps the unit suite offline while exercising the real module.
    """
    repo_root = Path(__file__).resolve().parents[1]
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))

    workdir = tempfile.TemporaryDirectory(prefix="lidar-tile-tests-")
    workdir_path = Path(workdir.name)
    old_cwd = os.getcwd()

    # Startup checks that every PROJ grid needed for vertical datum conversion
    # exists. The mock tests do not run PROJ conversions, so empty placeholders
    # satisfy the check without downloading the ~110 MB grids.
    proj_data = workdir_path / "proj"
    proj_data.mkdir()
    import pyproj.datadir
    shutil.copyfile(
        find_proj_db(pyproj.datadir.get_data_dir()), proj_data / "proj.db"
    )
    from download_proj_grids import PROJ_GRIDS
    for grid_name in PROJ_GRIDS:
        (proj_data / grid_name).touch()

    env_defaults = {
        "AWS_DEFAULT_REGION": "us-east-2",
        "AWS_ACCESS_KEY_ID": "test",
        "AWS_SECRET_ACCESS_KEY": "test",
        "AWS_EC2_METADATA_DISABLED": "true",
        "MPLCONFIGDIR": str(workdir_path / "mplconfig"),
        "PROJ_DATA": str(proj_data),
        "SERVER_VERSION": "test",
    }
    missing = object()
    saved = {key: os.environ.get(key, missing) for key in env_defaults}
    # In Lambda mode the generator ignores the temporary working directory's
    # cache and uses /tmp instead, which would make this fixture hit S3/GitHub.
    lambda_present = "AWS_LAMBDA_FUNCTION_NAME" in os.environ
    lambda_function_name = os.environ.pop("AWS_LAMBDA_FUNCTION_NAME", None)

    try:
        os.chdir(workdir_path)
        os.environ.update(env_defaults)

        gdf = gpd.GeoDataFrame(
            {
                "name": ["test-dataset"],
                "url": ["test-dataset"],
                "count": [1000],
            },
            geometry=[box(-100.0, 30.0, -90.0, 40.0)],
            crs="EPSG:4326",
        )
        gdf_3857 = gdf.to_crs("EPSG:3857")
        with open("3dep_cache.pkl", "wb") as cache_file:
            pickle.dump(
                (
                    gdf,
                    gdf["name"],
                    gdf["url"],
                    gdf["count"],
                    gdf.geometry,
                    gdf_3857.geometry,
                ),
                cache_file,
            )

        import lidar_tile_generator

        yield lidar_tile_generator
    finally:
        os.chdir(old_cwd)
        for key, value in saved.items():
            if value is missing:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        if lambda_present:
            os.environ["AWS_LAMBDA_FUNCTION_NAME"] = lambda_function_name
        else:
            os.environ.pop("AWS_LAMBDA_FUNCTION_NAME", None)
        workdir.cleanup()
