import base64
import json
from pathlib import Path

import pytest
from shapely.geometry import box


EXTENT_3857 = box(-8237644.0, 4974520.0, -8237000.0, 4975164.0)
TILE_URL_CASES = json.loads(
    (Path(__file__).parent / "tile_url_cases.json").read_text()
)
PYTHON_TILE_URL_CASES = [case for case in TILE_URL_CASES if "python" in case]


def path_parameters(url):
    segments = url.removeprefix("/").split("/")
    return dict(zip(("grid_method", "zoom", "x", "y"), segments))


def event_from_url(url):
    return {"pathParameters": path_parameters(url)}


def test_gcs_to_proj_converts_to_web_mercator(generator):
    import mercantile

    polygon = box(-74.05, 40.68, -74.03, 40.70)

    projected = generator.gcs_to_proj(polygon)

    left, bottom = mercantile.xy(-74.05, 40.68)
    right, top = mercantile.xy(-74.03, 40.70)
    assert projected.area > polygon.area
    assert projected.bounds == pytest.approx((left, bottom, right, top), rel=1e-5)


def test_ground_area_m2_removes_web_mercator_stretch(generator):
    polygon = box(-1.0, 44.0, 1.0, 46.0)

    ground_area = generator.ground_area_m2(polygon)
    mercator_area = generator.gcs_to_proj(polygon).area

    assert ground_area / mercator_area == pytest.approx(0.5, rel=0.03)


def test_tile_to_aoi_matches_mercator_bounds_without_expansion(generator):
    import mercantile

    bounds = mercantile.xy_bounds(77030, 97566, 18)

    aoi = generator.tile_to_aoi(18, 77030, 97566, expand_factor=0)

    assert aoi.bounds == pytest.approx(
        (bounds.left, bounds.bottom, bounds.right, bounds.top), abs=1e-5
    )


def test_tile_to_aoi_expands_outward(generator):
    unexpanded = generator.tile_to_aoi(18, 77030, 97566, expand_factor=0)
    expanded = generator.tile_to_aoi(18, 77030, 97566, expand_factor=0.2)

    assert expanded.area > unexpanded.area
    assert expanded.contains(unexpanded)


def test_get_tile_filename_uses_local_or_lambda_base(generator, monkeypatch, tmp_path):
    monkeypatch.delenv("AWS_LAMBDA_FUNCTION_NAME", raising=False)
    monkeypatch.chdir(tmp_path)

    assert (
        generator.get_tile_filename("min", 18, 77030, 97566)
        == "./min/18/77030/97566.jpg"
    )

    monkeypatch.setenv("AWS_LAMBDA_FUNCTION_NAME", "test-function")
    assert (
        generator.get_tile_filename("min", 18, 77030, 97566)
        == "/tmp/min/18/77030/97566.jpg"
    )


def test_build_pdal_pipeline_reads_each_dataset(generator):
    pipeline = generator.build_pdal_pipeline(
        EXTENT_3857,
        ["dataset-a", "dataset-b"],
        0.65,
        filterNoise=False,
        reclassify=False,
        savePointCloud=False,
    )

    stages = pipeline["pipeline"]
    assert len(stages) == 4
    assert stages[0] == {
        "type": "readers.ept",
        "filename": "https://dsg9qw31ql1tp.cloudfront.net/dataset-a/ept.json",
        "polygon": str(EXTENT_3857),
        "requests": 3,
        "resolution": 0.65,
    }
    assert stages[1]["filename"] == (
        "https://dsg9qw31ql1tp.cloudfront.net/dataset-b/ept.json"
    )
    assert stages[2] == {
        "type": "filters.ferry",
        "dimensions": "=>Classification",
    }
    assert stages[3] == {
        "type": "filters.reprojection",
        "out_srs": "EPSG:3857",
    }


def test_build_pdal_pipeline_adds_optional_filters_and_writer(generator):
    pipeline = generator.build_pdal_pipeline(
        EXTENT_3857,
        ["dataset-a"],
        0.5,
        filterNoise=True,
        reclassify=True,
        savePointCloud=True,
        outCRS=4326,
        pc_outName="points",
        pc_outType="laz",
    )

    stages = pipeline["pipeline"]
    assert stages[-1] == {
        "type": "writers.las",
        "compression": "laszip",
        "filename": "points.laz",
    }
    assert stages[-2] == {"type": "filters.reprojection", "out_srs": "EPSG:4326"}
    assert any(
        stage.get("type") == "filters.range"
        and stage.get("limits") == "Classification![18:18]"
        for stage in stages
    )
    assert any(
        stage.get("type") == "filters.assign"
        and stage.get("value") == "Classification = 0"
        for stage in stages
    )
    assert any(stage.get("type") == "filters.smrf" for stage in stages)


def test_build_pdal_pipeline_rejects_unknown_writer_type(generator):
    with pytest.raises(Exception, match="las.*laz"):
        generator.build_pdal_pipeline(
            EXTENT_3857,
            ["dataset-a"],
            0.5,
            savePointCloud=True,
            pc_outType="xyz",
        )


def test_make_dem_pipeline_configures_dsm_writer(generator):
    pipeline = generator.make_DEM_pipeline(
        EXTENT_3857,
        ["dataset-a"],
        pc_resolution=0.0,
        dem_resolution=0.5,
        filterNoise=False,
        reclassify=False,
        savePointCloud=False,
        demType="dsm",
        gridMethod="min",
        dem_outName="tile",
        dem_outExt="tif",
    )

    writer = pipeline["pipeline"][-1]
    bounds = EXTENT_3857.bounds
    assert writer == {
        "type": "writers.gdal",
        "filename": "tile.tif",
        "gdaldriver": "GTiff",
        "nodata": -9999,
        "output_type": "min",
        "resolution": 0.5,
        "bounds": (
            f"([{bounds[0]}, {bounds[2]}], [{bounds[1]}, {bounds[3]}])"
        ),
        "gdalopts": (
            "COMPRESS=LZW,TILED=YES,blockxsize=256,blockysize=256,"
            "COPY_SRC_OVERVIEWS=YES"
        ),
    }


def test_make_dem_pipeline_dtm_adds_ground_filter(generator):
    pipeline = generator.make_DEM_pipeline(
        EXTENT_3857,
        ["dataset-a"],
        pc_resolution=0.0,
        dem_resolution=0.5,
        filterNoise=False,
        savePointCloud=False,
        demType="dtm",
        gridMethod="mean",
        dem_outName="tile",
        dem_outExt="tif",
    )

    stages = pipeline["pipeline"]
    assert any(
        stage.get("type") == "filters.range"
        and stage.get("limits") == "Classification[2:2]"
        for stage in stages
    )
    assert stages[-1]["type"] == "writers.gdal"


def test_make_dem_pipeline_rejects_unknown_dem_type(generator):
    with pytest.raises(Exception, match="dsm.*dtm"):
        generator.make_DEM_pipeline(
            EXTENT_3857,
            ["dataset-a"],
            pc_resolution=0.0,
            dem_resolution=0.5,
            demType="other",
        )


@pytest.mark.parametrize(
    "case",
    PYTHON_TILE_URL_CASES,
    ids=[case["name"] for case in PYTHON_TILE_URL_CASES],
)
def test_lambda_handler_handles_shared_tile_urls(
    generator, monkeypatch, tmp_path, case
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CLOUDFRONT_DOMAIN", "example.cloudfront.net")
    monkeypatch.setattr(generator, "save_tile_to_s3", lambda *args: None)

    expected = case["python"]
    fake_tile_bytes = b"fake jpeg tile"
    if expected.get("cached"):
        params = path_parameters(case["url"])
        tile_filename = generator.get_tile_filename(
            params["grid_method"],
            int(params["zoom"]),
            int(params["x"]),
            int(params["y"].rsplit(".", 1)[0]),
        )
        tile_path = Path(tile_filename)
        tile_path.parent.mkdir(parents=True, exist_ok=True)
        tile_path.write_bytes(fake_tile_bytes)

    response = generator.lambda_handler(event_from_url(case["url"]), None)

    assert response["statusCode"] == expected["statusCode"]
    if "bodyContains" in expected:
        assert expected["bodyContains"] in response["body"]
    if "location" in expected:
        assert response["headers"]["Location"] == expected["location"]
    if "cacheControl" in expected:
        assert response["headers"]["Cache-Control"] == expected["cacheControl"]
    if expected.get("bodyShape") == "base64-tile":
        assert response["isBase64Encoded"] is True
        assert response["headers"]["Content-Type"] == "image/jpeg"
        assert response["headers"]["Content-Encoding"] == "base64"
        assert base64.b64decode(response["body"]) == fake_tile_bytes


def test_lambda_handler_redirects_uncached_tile_with_no_data(
    generator, monkeypatch, tmp_path
):
    """An uncached tile with no LIDAR coverage redirects to no_data.jpg.

    The shared URL cases that expect a redirect either stop before generation
    (unsupported zoom, malformed path) or serve a cached tile, so deleting the
    handler's no-data branch after get_3dep_data reports nothing would leave
    the suite green. This pins that path.
    """
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CLOUDFRONT_DOMAIN", "example.cloudfront.net")
    monkeypatch.setattr(
        generator, "get_3dep_data", lambda *args, **kwargs: (None, {})
    )

    response = generator.lambda_handler(
        event_from_url("/min/18/131072/87176.jpg"), None
    )

    assert response["statusCode"] == 302
    assert response["headers"]["Location"] == (
        "https://example.cloudfront.net/no_data.jpg"
    )
    assert response["headers"]["Cache-Control"] == "public, max-age=86400"
    assert response["body"] == ""
    assert not (tmp_path / "min").exists()


def make_disk_dsm(generator, tmp_path, values):
    """Write a Web Mercator DSM covering a tile and reopen it from disk."""
    import numpy as np
    import rasterio
    from rasterio.transform import from_bounds
    import rioxarray

    zoom, x, y = 18, 77030, 97566
    aoi = generator.tile_to_aoi(
        zoom, x, y, expand_factor=generator.TILE_EXPANSION_FACTOR
    )
    height, width = values.shape
    path = tmp_path / "dsm.tif"
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        height=height,
        width=width,
        count=1,
        dtype="float32",
        crs="EPSG:3857",
        transform=from_bounds(*aoi.bounds, width=width, height=height),
    ) as dst:
        dst.write(np.asarray(values, dtype="float32"), 1)
    return rioxarray.open_rasterio(path, masked=True).squeeze()


def direct_normalization(generator, dsm, zoom, x, y):
    """Center and scale the tile-grid values directly, without high-pass filtering."""
    import mercantile
    import numpy as np
    from scipy.ndimage import map_coordinates
    from shapely.geometry import box

    bounds = mercantile.bounds(x, y, zoom)
    aoi = generator.gcs_to_proj(
        box(bounds.west, bounds.south, bounds.east, bounds.north)
    )
    west, south, east, north = aoi.bounds
    src_transform = dsm.rio.transform()
    cropped = np.asarray(dsm.fillna(dsm.mean())).squeeze()
    size = max(1, round((east - west) / abs(src_transform.a)),
               round((north - south) / abs(src_transform.e)))
    xs = west + (np.arange(size) + 0.5) * (east - west) / size
    ys = north - (np.arange(size) + 0.5) * (north - south) / size
    cols = (xs - src_transform.c) / src_transform.a - 0.5
    rows = (ys - src_transform.f) / src_transform.e - 0.5
    cc, rr = np.meshgrid(cols, rows)
    cropped = map_coordinates(cropped, [rr, cc], order=1, mode="nearest")
    cropped -= np.median(cropped)
    cropped /= np.max(np.abs(cropped))
    return (cropped + 1) / 2


@pytest.mark.parametrize("grid_method", ["stdev", "count"])
def test_process_dsm_renders_stdev_and_count_without_high_pass(
    generator, tmp_path, grid_method
):
    """Point-statistic grids keep their broad structure instead of edges only."""
    import logging

    import numpy as np

    values = np.linspace(1.0, 100.0, 100)[None, :] * np.ones((100, 1))
    dsm = make_disk_dsm(generator, tmp_path, values)

    result = generator.process_dsm(
        dsm, grid_method, 18, 77030, 97566, logging.getLogger("test")
    )
    expected = direct_normalization(generator, dsm, 18, 77030, 97566)

    assert result.shape == expected.shape
    assert np.allclose(result, expected)
    assert result.max() - result.min() == pytest.approx(1.0, abs=0.05)


def test_process_dsm_high_passes_elevation_methods(generator, tmp_path):
    """Elevation methods still smooth away the broad ramp."""
    import logging

    import numpy as np

    values = np.linspace(1.0, 100.0, 100)[None, :] * np.ones((100, 1))
    dsm = make_disk_dsm(generator, tmp_path, values)

    result = generator.process_dsm(
        dsm, "min", 18, 77030, 97566, logging.getLogger("test")
    )
    expected = direct_normalization(generator, dsm, 18, 77030, 97566)

    assert not np.allclose(result, expected)


def make_dsm_from_bounds(tmp_path, values, bounds):
    """Write a Web Mercator DSM with explicit bounds and return it masked."""
    import numpy as np
    import rasterio
    from rasterio.transform import from_bounds
    import rioxarray

    height, width = values.shape
    path = tmp_path / f"dsm-{height}x{width}.tif"
    west, south, east, north = bounds
    with rasterio.open(
        path,
        "w",
        driver="GTiff",
        height=height,
        width=width,
        count=1,
        dtype="float32",
        crs="EPSG:3857",
        transform=from_bounds(west, south, east, north, width, height),
    ) as dst:
        dst.write(np.asarray(values, dtype="float32"), 1)
    return rioxarray.open_rasterio(path, masked=True).squeeze()


def test_process_dsm_squares_off_by_one_rectangular_raster(
    generator, tmp_path
):
    """A 75x76 raster yields an explicit 76x76 grid aligned to source rows."""
    import logging

    import mercantile
    import numpy as np

    zoom, x, y = 18, 77030, 97566
    tile = mercantile.xy_bounds(x, y, zoom)
    bounds = (tile.left, tile.bottom, tile.right, tile.top)
    values = np.repeat(np.arange(76, dtype=float)[:, None], 75, axis=1)
    dsm = make_dsm_from_bounds(tmp_path, values, bounds)

    result = generator.process_dsm(
        dsm, "stdev", zoom, x, y, logging.getLogger("test")
    )

    assert result.shape == (76, 76)
    expected_rows = np.linspace(0.0, 1.0, 76)[:, None]
    assert np.allclose(result, np.repeat(expected_rows, 76, axis=1))


def test_process_dsm_squares_partially_overlapping_raster(generator, tmp_path):
    """A half-width raster yields a square grid with explicit sample positions."""
    import logging

    import mercantile
    import numpy as np

    zoom, x, y = 18, 77030, 97566
    tile = mercantile.xy_bounds(x, y, zoom)
    step = (tile.right - tile.left) / 76
    bounds = (
        tile.left,
        tile.bottom,
        tile.left + 38 * step,
        tile.top,
    )
    rows = np.arange(76, dtype=float)[:, None]
    cols = np.arange(38, dtype=float)[None, :]
    dsm = make_dsm_from_bounds(tmp_path, rows * 100 + cols, bounds)

    result = generator.process_dsm(
        dsm, "stdev", zoom, x, y, logging.getLogger("test")
    )

    assert result.shape == (76, 76)
    expected_values = np.array([
        100 * row + min(col, 37)
        for row in range(76)
        for col in range(76)
    ], dtype=float).reshape(76, 76)
    assert np.allclose(result, expected_values / 7537.0)
