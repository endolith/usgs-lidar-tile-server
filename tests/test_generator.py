import base64
import json
import logging
import math
import re
import struct
from pathlib import Path
from types import SimpleNamespace

from botocore.exceptions import ClientError
import numpy as np
import piexif
import pytest
from PIL import Image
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


@pytest.mark.parametrize(
    ("density_pts_m2", "expected_cell_m"),
    [
        (0, float("inf")),
        (-1, float("inf")),
        (2, 1.0),
        (8, 0.5),
    ],
)
def test_density_cell_m_holds_two_returns_per_cell(
    generator, density_pts_m2, expected_cell_m
):
    cell_m = generator.density_cell_m(density_pts_m2)

    if math.isinf(expected_cell_m):
        assert math.isinf(cell_m)
    else:
        assert cell_m == pytest.approx(expected_cell_m)


@pytest.mark.parametrize(
    ("density_pts_m2", "latitude", "expected_zoom"),
    [
        (0, 41.7, 0),
        (1e-12, 41.7, 0),
        (6.16, 43.80, 17),
        (19.58, 41.74, 18),
        (70.41, 37.77, 19),
        (150.0, 37.77, 20),
        (600.0, 37.77, 21),
        (1e6, 37.77, 22),
    ],
)
def test_max_zoom_for_density_scales_with_density_and_clamps(
    generator, density_pts_m2, latitude, expected_zoom
):
    assert (
        generator.max_zoom_for_density(density_pts_m2, latitude)
        == expected_zoom
    )


def test_tile_density_sums_overlapping_dataset_densities(generator):
    import mercantile

    tile = mercantile.tile(-97.0, 35.0, 10)
    bounds = mercantile.bounds(tile.x, tile.y, tile.z)
    footprint = box(bounds.west, bounds.south, bounds.east, bounds.north)
    footprint_area = generator.ground_area_m2(footprint)
    densities = (4.0, 2.5)
    datasets = [
        (
            f"dataset-{index}",
            footprint,
            "https://example.invalid/ept.json",
            0,
            density * footprint_area,
        )
        for index, density in enumerate(densities)
    ]

    assert generator.tile_density_pts_m2(
        tile.z, tile.x, tile.y, datasets
    ) == pytest.approx(sum(densities))
    assert generator.tile_density_pts_m2(tile.z, tile.x, tile.y, []) == 0.0


def test_dsm_and_ept_resolution_m_uses_one_sample_per_output_pixel(generator):
    x, y, zoom = 77030, 97566, 18
    span_m = generator.tile_max_side_meters_3857(x, y, zoom)
    expected_dsm_m = span_m / generator.TILE_PNG_PX

    dsm_m, pc_m = generator.dsm_and_ept_resolution_m(x, y, zoom, 0)

    assert dsm_m == pytest.approx(expected_dsm_m)
    assert pc_m == pytest.approx(max(expected_dsm_m * 0.65, 0.12))


def test_dsm_and_ept_resolution_m_uses_density_limited_cell(generator):
    x, y, zoom = 77030, 97566, 18
    density_pts_m2 = 0.5
    cos_lat = math.cos(
        math.radians(generator.tile_center_latitude(x, y, zoom))
    )
    span_m = generator.tile_max_side_meters_3857(x, y, zoom)
    pixel_ground_m = span_m * cos_lat / generator.TILE_PNG_PX
    max_ground_m = span_m * cos_lat / generator.MIN_DSM_CELLS_PER_TILE
    density_ground_m = generator.density_cell_m(density_pts_m2)
    expected_dsm_m = density_ground_m / cos_lat

    assert pixel_ground_m < density_ground_m < max_ground_m
    dsm_m, pc_m = generator.dsm_and_ept_resolution_m(
        x, y, zoom, density_pts_m2
    )

    assert dsm_m == pytest.approx(expected_dsm_m)
    assert pc_m == pytest.approx(max(expected_dsm_m * 0.65, 0.12))


def test_dsm_and_ept_resolution_m_caps_sparse_density_cell(generator):
    x, y, zoom = 77030, 97566, 18
    cos_lat = math.cos(
        math.radians(generator.tile_center_latitude(x, y, zoom))
    )
    span_m = generator.tile_max_side_meters_3857(x, y, zoom)
    max_ground_m = span_m * cos_lat / generator.MIN_DSM_CELLS_PER_TILE
    expected_dsm_m = max_ground_m / cos_lat

    assert generator.density_cell_m(1e-9) > max_ground_m
    dsm_m, pc_m = generator.dsm_and_ept_resolution_m(
        x, y, zoom, 1e-9
    )

    assert dsm_m == pytest.approx(expected_dsm_m)
    assert pc_m == pytest.approx(max(expected_dsm_m * 0.65, 0.12))


def test_high_pass_sigma_px_scales_with_dsm_cell_and_clamps(generator):
    assert generator.high_pass_sigma_px(
        generator.DETAIL_DSM_RESOLUTION_M
    ) == pytest.approx(5.0)
    assert generator.high_pass_sigma_px(2.0) == pytest.approx(10.0)
    assert generator.high_pass_sigma_px(0.01) == pytest.approx(4.0)
    assert generator.high_pass_sigma_px(100.0) == pytest.approx(26.0)


def test_gaussian_truncate_keeps_default_when_kernel_fits_buffered_halo(
    generator,
):
    x, y, zoom = 77030, 97566, 18
    sigma_px = 5.0
    dsm_resolution_m = 0.5

    truncate = generator.gaussian_truncate_for_tile(
        zoom, x, y, dsm_resolution_m, sigma_px)
    unexpanded = generator.tile_to_aoi(zoom, x, y, expand_factor=0)
    expanded = generator.tile_to_aoi(
        zoom, x, y, expand_factor=generator.TILE_EXPANSION_FACTOR)
    halo_cells = min(
        unexpanded.bounds[0] - expanded.bounds[0],
        expanded.bounds[2] - unexpanded.bounds[2],
        unexpanded.bounds[1] - expanded.bounds[1],
        expanded.bounds[3] - unexpanded.bounds[3],
    ) / dsm_resolution_m

    assert truncate == pytest.approx(4.0)
    assert int(truncate * sigma_px + 0.5) <= math.floor(halo_cells)


def test_gaussian_truncate_caps_kernel_to_coarse_tile_halo(generator):
    x, y, zoom = 0, 0, 0
    span_m = generator.tile_max_side_meters_3857(x, y, zoom)
    dsm_resolution_m = span_m / generator.MIN_DSM_CELLS_PER_TILE
    cos_lat = math.cos(
        math.radians(generator.tile_center_latitude(x, y, zoom)))
    sigma_px = generator.high_pass_sigma_px(dsm_resolution_m * cos_lat)

    truncate = generator.gaussian_truncate_for_tile(
        zoom, x, y, dsm_resolution_m, sigma_px)
    max_radius = math.floor(
        generator.TILE_EXPANSION_FACTOR * span_m / dsm_resolution_m)

    assert truncate < 4.0
    assert int(truncate * sigma_px + 0.5) <= max_radius


def test_gaussian_truncate_nonpositive_sigma(generator):
    assert generator.gaussian_truncate_for_tile(
        0, 0, 0, 1.0, 0.0) == 0.0


def test_tile_lon_lat_bounds_match_mercantile(generator):
    import mercantile

    x, y, zoom = 77030, 97566, 18
    expected = mercantile.bounds(x, y, zoom)

    bounds = generator.tile_lon_lat_bounds(x, y, zoom)

    assert bounds == pytest.approx(
        (expected.west, expected.east, expected.south, expected.north),
        abs=1e-6,
    )


def test_tile_intersects_3dep_gates_by_coverage_region(generator):
    assert generator.tile_intersects_3dep(77154, 98583, 18) is True
    assert generator.tile_intersects_3dep(131072, 87176, 18) is False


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
        == "./v2/min/18/77030/97566.jpg"
    )

    monkeypatch.setenv("AWS_LAMBDA_FUNCTION_NAME", "test-function")
    assert (
        generator.get_tile_filename("min", 18, 77030, 97566)
        == "/tmp/v2/min/18/77030/97566.jpg"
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


def test_make_dem_pipeline_reads_cached_point_cloud_instead_of_ept(generator):
    pipeline = generator.make_DEM_pipeline(
        EXTENT_3857,
        ["dataset-a"],
        pc_resolution=0.65,
        dem_resolution=0.5,
        filterNoise=False,
        reclassify=False,
        savePointCloud=False,
        demType="dsm",
        gridMethod="min",
        dem_outName="tile",
        dem_outExt="tif",
        pc_input_filename="cached/tile.laz",
    )

    stages = pipeline["pipeline"]
    assert stages[0] == {
        "type": "readers.las",
        "filename": "cached/tile.laz",
    }
    assert all(stage["type"] != "readers.ept" for stage in stages)
    assert stages[1] == {
        "type": "filters.ferry",
        "dimensions": "=>Classification",
    }
    assert stages[2] == {
        "type": "filters.reprojection",
        "out_srs": "EPSG:3857",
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
    monkeypatch.setattr(generator, "save_tile_to_s3", lambda *args: True)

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
    """A covered but uncached tile with no data redirects to no_data.jpg.

    Out-of-coverage shared URL cases now stop at the coverage check before
    generation, so deleting the handler's no-data branch after get_3dep_data
    reports nothing would leave the suite green. This pins that path using a
    covered tile that passes the coverage check.
    """
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("CLOUDFRONT_DOMAIN", "example.cloudfront.net")
    calls = []
    monkeypatch.setattr(
        generator,
        "get_3dep_data",
        lambda *args, **kwargs: calls.append((args, kwargs)) or (None, None, None),
    )

    response = generator.lambda_handler(
        event_from_url("/min/18/77154/98583.jpg"), None
    )

    assert len(calls) == 1

    assert response["statusCode"] == 302
    assert response["headers"]["Location"] == (
        "https://example.cloudfront.net/no_data.jpg"
    )
    assert response["headers"]["Cache-Control"] == "public, max-age=86400"
    assert response["body"] == ""
    assert not (tmp_path / "min").exists()


def test_lambda_handler_rejects_unknown_grid_method_before_parsing_coords(
    generator, monkeypatch
):
    """Direct API Gateway calls get the same method allowlist as CloudFront."""
    monkeypatch.setenv("CLOUDFRONT_DOMAIN", "example.cloudfront.net")
    monkeypatch.setattr(
        generator,
        "_generate_tile",
        lambda *args: pytest.fail("invalid grid method must not generate a tile"),
    )

    response = generator.lambda_handler(
        {
            "pathParameters": {
                "grid_method": "elevation",
                "zoom": "not-a-number",
                "x": "not-a-number",
                "y": "not-a-number.jpg",
            }
        },
        None,
    )

    assert response["statusCode"] == 404
    assert response["headers"]["Content-Type"] == "application/json"
    assert json.loads(response["body"]) == {
        "message": (
            "Invalid grid method. Allowed: min, max, stdev, mean, idw, count."
        )
    }


def test_lambda_handler_redirects_out_of_coverage_before_generation(
    generator, monkeypatch
):
    monkeypatch.setenv("CLOUDFRONT_DOMAIN", "example.cloudfront.net")
    monkeypatch.setattr(
        generator,
        "_generate_tile",
        lambda *args: pytest.fail("out-of-coverage tile must not generate"),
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
    """Center and scale the clipped values directly, without high-pass filtering."""
    import mercantile
    import numpy as np
    from shapely.geometry import box

    filled = dsm.fillna(dsm.mean())
    bounds = mercantile.bounds(x, y, zoom)
    aoi = generator.gcs_to_proj(
        box(bounds.west, bounds.south, bounds.east, bounds.north)
    )
    cropped = filled.rio.clip([aoi], from_disk=True).values
    if cropped.ndim == 3:
        cropped = cropped.squeeze()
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
        dsm, grid_method, 18, 77030, 97566, logging.getLogger("test"),
        generator.DETAIL_DSM_RESOLUTION_M,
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
        dsm, "min", 18, 77030, 97566, logging.getLogger("test"),
        generator.DETAIL_DSM_RESOLUTION_M,
    )
    expected = direct_normalization(generator, dsm, 18, 77030, 97566)

    assert not np.allclose(result, expected)


def test_lambda_handler_returns_tile_when_s3_overwrite_is_skipped(
    generator, monkeypatch, caplog
):
    monkeypatch.setenv("CLOUDFRONT_DOMAIN", "example.cloudfront.net")
    monkeypatch.setattr(
        generator,
        "_generate_tile",
        lambda *args: (b"fresh tile", "image/jpeg", 200, True),
    )
    monkeypatch.setattr(generator, "save_tile_to_s3", lambda *args: False)
    logger = logging.getLogger("test-lambda-s3-skip")

    with caplog.at_level(logging.INFO, logger=logger.name):
        response = generator.lambda_handler(
            event_from_url("/min/18/77154/98583.jpg"), None
        )

    assert response["statusCode"] == 200
    assert base64.b64decode(response["body"]) == b"fresh tile"
    assert response["headers"]["Cache-Control"] == "public, max-age=86400"
    assert "already exists in S3; skipped overwrite" in caplog.text


def test_lambda_handler_skips_s3_upload_for_tile_without_metadata(
    generator, monkeypatch
):
    """A served tile with incomplete EXIF must not become an immutable S3 object."""
    monkeypatch.setenv("CLOUDFRONT_DOMAIN", "example.cloudfront.net")
    monkeypatch.setattr(
        generator,
        "_generate_tile",
        lambda *args: (b"unembedded tile", "image/jpeg", 200, False),
    )
    monkeypatch.setattr(
        generator,
        "save_tile_to_s3",
        lambda *args: pytest.fail("incomplete tile must not be uploaded to S3"),
    )

    response = generator.lambda_handler(
        event_from_url("/min/18/77154/98583.jpg"), None
    )

    assert response["statusCode"] == 200
    assert response["headers"]["Content-Type"] == "image/jpeg"
    assert response["headers"]["Cache-Control"] == "no-store"
    assert base64.b64decode(response["body"]) == b"unembedded tile"


def test_save_tile_to_s3_creates_new_key_without_overwriting(
    generator, monkeypatch
):
    calls = []

    def put_object(**kwargs):
        calls.append(kwargs)

    monkeypatch.setattr(
        generator, "s3", SimpleNamespace(put_object=put_object)
    )

    assert generator.save_tile_to_s3(b"tile bytes", "min/18/1/2.jpg") is True
    assert calls == [
        {
            "Bucket": generator.BUCKET_NAME,
            "Key": "min/18/1/2.jpg",
            "Body": b"tile bytes",
            "ContentType": "image/jpeg",
            "IfNoneMatch": "*",
        }
    ]


@pytest.mark.parametrize(
    "error_response",
    [
        {
            "Error": {"Code": "PreconditionFailed"},
            "ResponseMetadata": {"HTTPStatusCode": 400},
        },
        {
            "Error": {"Code": "ConditionalRequestConflict"},
            "ResponseMetadata": {"HTTPStatusCode": 412},
        },
    ],
    ids=["precondition-code", "http-412"],
)
def test_save_tile_to_s3_treats_existing_key_as_skipped(
    generator, monkeypatch, error_response
):
    def put_object(**kwargs):
        raise ClientError(error_response, "PutObject")

    monkeypatch.setattr(
        generator, "s3", SimpleNamespace(put_object=put_object)
    )

    assert generator.save_tile_to_s3(b"tile", "min/18/1/2.jpg") is False


def test_save_tile_to_s3_propagates_unexpected_errors(generator, monkeypatch):
    error = ClientError(
        {
            "Error": {"Code": "AccessDenied"},
            "ResponseMetadata": {"HTTPStatusCode": 403},
        },
        "PutObject",
    )

    def put_object(**kwargs):
        raise error

    monkeypatch.setattr(
        generator, "s3", SimpleNamespace(put_object=put_object)
    )

    with pytest.raises(ClientError) as exc_info:
        generator.save_tile_to_s3(b"tile", "min/18/1/2.jpg")

    assert exc_info.value is error


def test_get_3dep_data_removes_partial_laz_when_pipeline_fails(
    generator, monkeypatch, tmp_path
):
    import mercantile

    tile = mercantile.tile(-97.0, 35.0, 18)
    monkeypatch.chdir(tmp_path)
    staged_paths = []

    class InterruptedPipeline:
        def __init__(self, pipeline_json):
            self.pipeline = json.loads(pipeline_json)

        def execute_streaming(self, chunk_size=None):
            writer = next(
                stage
                for stage in self.pipeline["pipeline"]
                if stage["type"] == "writers.las"
            )
            path = Path(writer["filename"]).resolve()
            path.write_bytes(b"partial point cloud")
            staged_paths.append(path)
            raise RuntimeError("pipeline interrupted")

    monkeypatch.setattr(generator.pdal, "Pipeline", InterruptedPipeline)

    with pytest.raises(RuntimeError, match="pipeline interrupted"):
        generator.get_3dep_data(
            tile.z, tile.x, tile.y, "min", logging.getLogger("test-3dep-failure")
        )

    assert len(staged_paths) == 1
    assert staged_paths[0].name.endswith(".tmp.laz")
    assert not staged_paths[0].exists()
    assert list(tmp_path.rglob("*.laz")) == []


def _metadata_with_sources(source_count):
    return {
        "sources": [
            {
                "name": f"Dataset {i:04d} " + "x" * 80,
                "num_points": 1_000_000 + i,
                "density_pts_m2": 2.5,
            }
            for i in range(source_count)
        ],
        "z_range": (10.0, 20.0),
        "grid_method": "min",
        "density_pts_m2": 2.5,
        "max_zoom": 18,
        "z_median": 15.0,
    }


def test_embed_metadata_jpg_caps_sources_and_keeps_details(
    generator, tmp_path
):
    jpg_path = tmp_path / "tile.jpg"
    Image.new("RGB", (16, 16), (10, 20, 30)).save(jpg_path, format="JPEG")
    metadata = _metadata_with_sources(400)

    metadata_embedded = generator.embed_metadata_jpg(
        str(jpg_path), metadata, logging.getLogger("test-exif-cap")
    )

    assert metadata_embedded is True
    exif = piexif.load(str(jpg_path))
    raw_comment = exif["Exif"][piexif.ExifIFD.UserComment]
    assert raw_comment.startswith(b"UNICODE\x00")
    comment = raw_comment[len(b"UNICODE\x00"):].decode("utf-16-be")
    assert len(comment.encode("utf-16-be")) <= (
        generator.MAX_EXIF_USER_COMMENT_BYTES
    )
    assert comment.startswith("Sources:\n- Dataset 0000 ")
    match = re.search(
        r"- \.\.\. (\d+) more datasets omitted \(EXIF size limit\)",
        comment,
    )
    assert match is not None
    included_lines = comment.split("\n\nDetails:\n", 1)[0].splitlines()[1:-1]
    assert 0 < len(included_lines) < len(metadata["sources"])
    assert len(included_lines) + int(match.group(1)) == len(
        metadata["sources"]
    )
    assert "\n\nDetails:\n- GDAL Method: min" in comment
    assert "- Elevation Range: +10m to +20m" in comment
    assert "- Median Elevation: +15m" in comment
    assert "- Max Zoom: 18" in comment
    assert list(tmp_path.glob("tile.jpg.*.tmp.jpg")) == []


def test_embed_metadata_jpg_keeps_tile_when_piexif_insert_fails(
    generator, monkeypatch, tmp_path, caplog
):
    jpg_path = tmp_path / "tile.jpg"
    Image.new("RGB", (16, 16), (10, 20, 30)).save(jpg_path, format="JPEG")
    original = jpg_path.read_bytes()

    def fail_insert(*args, **kwargs):
        raise struct.error("exif segment too large")

    monkeypatch.setattr(generator.piexif, "insert", fail_insert)
    logger = logging.getLogger("test-exif-failure")

    with caplog.at_level(logging.WARNING, logger=logger.name):
        metadata_embedded = generator.embed_metadata_jpg(
            str(jpg_path), _metadata_with_sources(1), logger
        )

    assert metadata_embedded is False
    assert jpg_path.read_bytes() == original
    assert "Could not embed EXIF metadata: exif segment too large" in (
        caplog.text
    )


def test_embed_metadata_jpg_preserves_original_when_temp_write_fails(
    generator, monkeypatch, tmp_path, caplog
):
    jpg_path = tmp_path / "tile.jpg"
    Image.new("RGB", (16, 16), (10, 20, 30)).save(jpg_path, format="JPEG")
    original = jpg_path.read_bytes()

    def fail_after_partial_write(exif_bytes, filename, new_file=None):
        assert new_file is not None
        Path(new_file).write_bytes(b"partial exif jpeg")
        raise OSError("no space left")

    monkeypatch.setattr(
        generator.piexif, "insert", fail_after_partial_write
    )
    logger = logging.getLogger("test-exif-partial-failure")

    with caplog.at_level(logging.WARNING, logger=logger.name):
        metadata_embedded = generator.embed_metadata_jpg(
            str(jpg_path), _metadata_with_sources(1), logger
        )

    assert metadata_embedded is False
    assert jpg_path.read_bytes() == original
    assert list(tmp_path.glob("tile.jpg.*.tmp.jpg")) == []
    assert "Could not embed EXIF metadata: no space left" in caplog.text


def test_embed_metadata_jpg_requires_server_version(
    generator, monkeypatch, tmp_path
):
    jpg_path = tmp_path / "tile.jpg"
    Image.new("RGB", (16, 16), (10, 20, 30)).save(jpg_path, format="JPEG")
    original = jpg_path.read_bytes()
    monkeypatch.delenv("SERVER_VERSION", raising=False)

    with pytest.raises(KeyError, match="SERVER_VERSION"):
        generator.embed_metadata_jpg(
            str(jpg_path),
            _metadata_with_sources(1),
            logging.getLogger("test-missing-server-version"),
        )

    assert jpg_path.read_bytes() == original


def test_save_tile_jpg_writes_cache_file_without_temp_leftovers(
    generator, monkeypatch, tmp_path
):
    monkeypatch.chdir(tmp_path)

    def write_partial_jpeg(self, filename_or_obj, *args, **kwargs):
        Path(filename_or_obj).write_bytes(b"jpeg bytes")

    monkeypatch.setattr(
        generator.FigureCanvasAgg, "print_jpg", write_partial_jpeg
    )

    tile_filename = generator.save_tile_jpg(
        np.zeros((256, 256)),
        18,
        77154,
        98583,
        "min",
        logging.getLogger("test-save-tile-success"),
        256,
    )

    cache_path = tmp_path / "v2/min/18/77154/98583.jpg"
    assert tile_filename == "./v2/min/18/77154/98583.jpg"
    assert cache_path.read_bytes() == b"jpeg bytes"
    assert list(cache_path.parent.glob("98583.jpg.*.tmp.jpg")) == []


def test_save_tile_jpg_preserves_existing_tile_on_render_failure(
    generator, monkeypatch, tmp_path
):
    monkeypatch.chdir(tmp_path)
    cache_path = tmp_path / "v2/min/18/77154/98583.jpg"
    cache_path.parent.mkdir(parents=True)
    cache_path.write_bytes(b"original tile")

    def fail_after_partial_render(self, filename_or_obj, *args, **kwargs):
        Path(filename_or_obj).write_bytes(b"partial jpeg")
        raise OSError("disk full")

    monkeypatch.setattr(
        generator.FigureCanvasAgg, "print_jpg", fail_after_partial_render
    )

    with pytest.raises(OSError, match="disk full"):
        generator.save_tile_jpg(
            np.zeros((256, 256)),
            18,
            77154,
            98583,
            "min",
            logging.getLogger("test-save-tile-failure"),
            256,
        )

    assert cache_path.read_bytes() == b"original tile"
    assert list(cache_path.parent.glob("98583.jpg.*.tmp.jpg")) == []


@pytest.mark.parametrize("metadata_embedded", [True, False])
def test_generate_tile_only_publishes_cache_after_metadata(
    generator, monkeypatch, tmp_path, metadata_embedded
):
    """A tile without EXIF metadata is served but never occupies the cache path."""
    monkeypatch.chdir(tmp_path)
    fetches = []

    def fake_get_3dep_data(*args):
        fetches.append(args)
        return np.zeros((8, 8)), _metadata_with_sources(1), 1.0

    def fake_save_tile_jpg(
        high_pass_dsm,
        zoom,
        x,
        y,
        grid_method,
        tile_logger,
        tile_size=256,
        destination=None,
    ):
        assert destination is not None
        Path(destination).parent.mkdir(parents=True, exist_ok=True)
        Path(destination).write_bytes(b"rendered jpeg")
        return destination

    monkeypatch.setattr(generator, "get_3dep_data", fake_get_3dep_data)
    monkeypatch.setattr(generator, "process_dsm", lambda dsm, *args: dsm)
    monkeypatch.setattr(generator, "save_tile_jpg", fake_save_tile_jpg)
    monkeypatch.setattr(
        generator,
        "embed_metadata_jpg",
        lambda *args: metadata_embedded,
    )

    result = generator._generate_tile("min", 18, 77154, 98583)

    assert result == (b"rendered jpeg", "image/jpeg", 200, metadata_embedded)
    cache_path = tmp_path / "v2/min/18/77154/98583.jpg"
    assert cache_path.exists() is metadata_embedded
    assert list(cache_path.parent.glob("98583.jpg.*.draft.jpg")) == []
    assert list(cache_path.parent.glob("98583.jpg.*.tmp.jpg")) == []

    retry_result = generator._generate_tile("min", 18, 77154, 98583)

    assert retry_result == result
    assert len(fetches) == (1 if metadata_embedded else 2)


def test_generate_tile_returns_404_above_density_limited_zoom(
    generator, monkeypatch, tmp_path
):
    """A well-formed zoom above the tile's density limit returns 404.

    Map clients treat 400 as a malformed request and stop asking for the
    tile; 404 lets them fall back to the parent tile. The gate runs before
    the tile cache lookup, so even a cached tile above the limit is rejected,
    while the zoom at the limit still serves the cached tile.
    """
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(generator, "tile_intersecting_polys", lambda *args: [])
    monkeypatch.setattr(generator, "tile_density_pts_m2", lambda *args: 1.0)
    monkeypatch.setattr(
        generator, "max_zoom_for_density", lambda density, latitude: 17
    )
    for zoom, x, y in ((17, 39381, 47760), (18, 77030, 97566)):
        tile_path = Path(generator.get_tile_filename("min", zoom, x, y))
        tile_path.parent.mkdir(parents=True, exist_ok=True)
        tile_path.write_bytes(b"fake jpeg tile")

    allowed_data, allowed_type, allowed_status = generator.generate_tile(
        "min", 17, 39381, 47760
    )
    tile_data, message, status_code = generator.generate_tile(
        "min", 18, 77030, 97566
    )

    assert allowed_data == b"fake jpeg tile"
    assert allowed_type == "image/jpeg"
    assert allowed_status == 200
    assert tile_data is None
    assert message == (
        "Tile not available at zoom 18: density supports up to zoom 17"
    )
    assert status_code == 404


def test_generate_tile_rejects_negative_zoom(generator):
    """A negative zoom reports 400 instead of failing tuple unpacking.

    generate_tile() unpacks the four-field result from _generate_tile(); the
    malformed-zoom branch must return all four so direct callers keep getting
    the documented status code.
    """
    tile_data, message, status_code = generator.generate_tile("min", -1, 0, 0)

    assert tile_data is None
    assert message == "Invalid zoom level: must be a non-negative integer"
    assert status_code == 400
