import pytest
from shapely.geometry import box


EXTENT_3857 = box(-8237644.0, 4974520.0, -8237000.0, 4975164.0)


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
    assert len(stages) == 3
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


def test_lambda_handler_rejects_missing_extension(generator):
    response = generator.lambda_handler(
        {
            "pathParameters": {
                "grid_method": "min",
                "zoom": "18",
                "x": "77030",
                "y": "97566",
            }
        },
        None,
    )

    assert response["statusCode"] == 400
    assert "Missing file extension" in response["body"]


def test_lambda_handler_rejects_bad_y_coordinate(generator):
    response = generator.lambda_handler(
        {
            "pathParameters": {
                "grid_method": "min",
                "zoom": "18",
                "x": "77030",
                "y": "not-a-number.jpg",
            }
        },
        None,
    )

    assert response["statusCode"] == 400
    assert "Invalid y coordinate" in response["body"]


def test_lambda_handler_rejects_non_jpg_extension(generator):
    response = generator.lambda_handler(
        {
            "pathParameters": {
                "grid_method": "min",
                "zoom": "18",
                "x": "77030",
                "y": "97566.png",
            }
        },
        None,
    )

    assert response["statusCode"] == 400
    assert "Unsupported file format" in response["body"]
