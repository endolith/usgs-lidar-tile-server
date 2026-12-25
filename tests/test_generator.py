import base64
import json
import logging
import os
from pathlib import Path

import pytest
from conftest import find_proj_db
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



def vertical_record(**overrides):
    """Return a complete vertical-index record for loader tests."""
    record = {
        "kind": "navd88",
        "unit": "m",
        "src_epsg": 5703,
        "assume": False,
        "mixed": False,
        "note": "",
        "target_epsg": 5703,
    }
    record.update(overrides)
    return record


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
        vertical_records=[vertical_record(), vertical_record()],
    )

    stages = pipeline["pipeline"]
    assert len(stages) == 4
    assert stages[0] == {
        "type": "readers.ept",
        "filename": "https://dsg9qw31ql1tp.cloudfront.net/dataset-a/ept.json",
        "polygon": str(EXTENT_3857),
        "requests": 3,
        "resolution": 0.65,
        "override_srs": "EPSG:3857+5703",
        "tag": "reader_0",
    }
    assert stages[1]["filename"] == (
        "https://dsg9qw31ql1tp.cloudfront.net/dataset-b/ept.json"
    )
    assert stages[2] == {
        "type": "filters.merge",
        "inputs": ["reader_0", "reader_1"],
        "tag": "merged",
    }
    assert stages[3] == {
        "type": "filters.ferry",
        "dimensions": "=>Classification",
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
        vertical_records=[vertical_record()],
    )

    stages = pipeline["pipeline"]
    assert stages[-1] == {
        "type": "writers.las",
        "compression": "laszip",
        "filename": "points.laz",
    }
    assert stages[-2] == {
        "type": "filters.reprojection",
        "in_srs": "EPSG:3857+5703",
        "out_srs": "EPSG:4326+5703",
        "error_on_failure": True,
    }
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


@pytest.mark.parametrize(
    "record, reclassify, out_crs",
    [
        (vertical_record(kind="ngvd29", src_epsg=7968), False, 4326),
        (
            vertical_record(kind="ellipsoidal", src_epsg=None),
            False,
            4326,
        ),
        (vertical_record(), True, 4326),
    ],
)
def test_build_pdal_pipeline_sets_error_on_failure_on_all_reprojections(
        generator, monkeypatch, record, reclassify, out_crs):
    """Every generated reprojection stage must fail on a bad point."""
    monkeypatch.setattr(
        generator, "_vertical_conversion_error",
        lambda src_srs, target_srs, sample_points_3857: None)

    pipeline = generator.build_pdal_pipeline(
        EXTENT_3857,
        ["dataset-a"],
        0.5,
        filterNoise=False,
        reclassify=reclassify,
        savePointCloud=False,
        outCRS=out_crs,
        vertical_records=[record],
        target_epsg=5703,
    )
    reprojections = [
        stage for stage in pipeline["pipeline"]
        if stage.get("type") == "filters.reprojection"
    ]

    assert reprojections
    assert all(stage.get("error_on_failure") is True
               for stage in reprojections)


def test_build_pdal_pipeline_reprojection_failure_raises(
        generator, tmp_path):
    """A failing point must fail the pipeline instead of being dropped."""
    import pdal

    pipeline = generator.build_pdal_pipeline(
        EXTENT_3857,
        ["dataset-a"],
        0.5,
        filterNoise=False,
        reclassify=False,
        savePointCloud=False,
        outCRS=4326,
        vertical_records=[vertical_record()],
        target_epsg=5703,
    )
    reprojections = [
        stage for stage in pipeline["pipeline"]
        if stage.get("type") == "filters.reprojection"
    ]
    assert reprojections
    assert all(stage.get("error_on_failure") is True
               for stage in reprojections)
    reprojection = reprojections[-1]
    points = tmp_path / "points.csv"
    points.write_text(
        "-8237000,4975000,100\n"
        "-8237000,4975000,NaN\n",
        encoding="utf-8",
    )
    execution = {
        "pipeline": [
            {
                "type": "readers.text",
                "filename": str(points),
                "separator": ",",
                "header": "X,Y,Z",
                "override_srs": reprojection["in_srs"],
            },
            {
                "type": "filters.reprojection",
                "in_srs": reprojection["in_srs"],
                "out_srs": reprojection["out_srs"],
                "error_on_failure": reprojection["error_on_failure"],
            },
        ]
    }

    with pytest.raises(RuntimeError, match="Couldn't reproject point"):
        pdal.Pipeline(json.dumps(execution)).execute()


def test_build_pdal_pipeline_rejects_unknown_writer_type(generator):
    with pytest.raises(Exception, match="las.*laz"):
        generator.build_pdal_pipeline(
            EXTENT_3857,
            ["dataset-a"],
            0.5,
            savePointCloud=True,
            pc_outType="xyz",
            vertical_records=[vertical_record()],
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
        vertical_records=[vertical_record()],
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
        vertical_records=[vertical_record()],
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
            vertical_records=[vertical_record()],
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


def test_build_pdal_pipeline_rejects_ballpark_vertical_conversion(
        generator, monkeypatch):
    """A missing vertical grid must fail rather than silently keep heights."""
    import pyproj
    from pyproj.exceptions import ProjError

    calls = []

    def fail_from_crs(src_srs, target_srs, **kwargs):
        calls.append((src_srs, target_srs, kwargs))
        raise ProjError("missing vertical grid")

    monkeypatch.setattr(
        pyproj.Transformer, "from_crs", staticmethod(fail_from_crs))
    record = {
        "kind": "ngvd29",
        "unit": "m",
        "src_epsg": 7968,
        "assume": False,
        "mixed": False,
        "target_epsg": 5703,
    }
    with pytest.raises(RuntimeError, match="ballpark"):
        generator.build_pdal_pipeline(
            EXTENT_3857,
            ["dataset-a"],
            0.5,
            filterNoise=False,
            reclassify=False,
            savePointCloud=False,
            vertical_records=[record],
            target_epsg=5703,
        )
    assert calls == [(
        "EPSG:3857+7968",
        "EPSG:3857+5703",
        {"always_xy": True, "allow_ballpark": False},
    )]


def test_vertical_conversion_error_rejects_non_finite_result(
        generator, monkeypatch):
    """A transform returning infinity at the tile cannot be accepted."""
    import pyproj

    class FakeTransformer:
        @staticmethod
        def from_crs(src_srs, target_srs, **kwargs):
            return FakeTransformer()

        def transform(self, *args):
            return (float("inf"), float("inf"), float("inf"))

    monkeypatch.setattr(pyproj, "Transformer", FakeTransformer)
    error = generator._vertical_conversion_error(
        "EPSG:3857+7968", "EPSG:3857+5703", [(-8237642.0, 4968191.0)])
    assert error is not None
    assert "non-finite" in str(error)


def test_convertible_dataset_indices_skips_unconvertible_source(
        generator, monkeypatch):
    """A mixed-datum tile skips an unconvertible source instead of failing."""
    samples = []

    def conversion_error(src_srs, target_srs, sample_points_3857):
        samples.append(sample_points_3857)
        if (src_srs, target_srs) == ("EPSG:3857+5703", "EPSG:3857+6641"):
            return RuntimeError("no real NAVD88 to PRVD02 transformation")
        return None

    monkeypatch.setattr(generator, "_vertical_conversion_error", conversion_error)
    names = ["prvd02-dataset", "navd88-dataset"]
    records = [
        {"kind": "prvd02", "src_epsg": 6641, "target_epsg": 6641},
        {"kind": "navd88", "src_epsg": 5703, "target_epsg": 5703},
    ]
    sample_points = generator._sample_points_3857(EXTENT_3857)

    kept = generator._convertible_dataset_indices(
        names, records, 6641, logging.getLogger(__name__), sample_points)

    assert kept == [0]
    assert samples == [sample_points]


def test_convertible_dataset_indices_skips_egm2008_when_first_leg_fails(
        generator, monkeypatch):
    """An EGM2008 source with an unreadable geoid grid is dropped alone."""
    def conversion_error(src_srs, target_srs, sample_points_3857):
        if (src_srs, target_srs) == ("EPSG:3857+3855", "EPSG:4979"):
            return RuntimeError("EGM2008 grid unavailable")
        return None

    monkeypatch.setattr(generator, "_vertical_conversion_error", conversion_error)
    names = ["egm2008-dataset", "navd88-dataset"]
    records = [
        {"kind": "egm2008", "src_epsg": 3855, "target_epsg": 5703},
        {"kind": "navd88", "src_epsg": 5703, "target_epsg": 5703},
    ]
    kept = generator._convertible_dataset_indices(
        names, records, 5703, logging.getLogger(__name__),
        generator._sample_points_3857(EXTENT_3857))

    assert kept == [1]


def test_convertible_dataset_indices_skips_unverified_sources(
        generator, caplog):
    """Assumed and mixed datasets are skipped even when another source remains."""
    names = ["assumed-dataset", "mixed-dataset", "navd88-dataset"]
    records = [
        vertical_record(assume=True, note="missing metadata"),
        vertical_record(mixed=True, src_epsg=6641, kind="prvd02"),
        vertical_record(),
    ]

    with caplog.at_level(logging.WARNING):
        kept = generator._convertible_dataset_indices(
            names, records, 5703, logging.getLogger(__name__),
            generator._sample_points_3857(EXTENT_3857))

    assert kept == [2]
    assert "Skipping dataset assumed-dataset" in caplog.text
    assert "Skipping dataset mixed-dataset" in caplog.text


@pytest.mark.parametrize(
    "flag, reason",
    [("assume", "assumed"), ("mixed", "mixed")],
)
def test_convertible_dataset_indices_rejects_unverified_matching_target(
        generator, flag, reason):
    """Matching target EPSG cannot bypass assumed/mixed safety checks."""
    record = vertical_record(**{flag: True})

    with pytest.raises(RuntimeError, match=reason):
        generator._convertible_dataset_indices(
            ["unsafe-dataset"], [record], 5703,
            logging.getLogger(__name__),
            generator._sample_points_3857(EXTENT_3857))


def test_convertible_dataset_indices_rejects_empty_dataset_list(generator):
    """An empty dataset list gives a clear error instead of IndexError."""
    with pytest.raises(RuntimeError, match="No datasets were available"):
        generator._convertible_dataset_indices(
            [], [], 5703, logging.getLogger(__name__),
            generator._sample_points_3857(EXTENT_3857))


def test_build_pdal_pipeline_rejects_unknown_vertical_datum(generator):
    """A non-ellipsoidal record without a source EPSG must fail loudly."""
    record = {
        "kind": "unknown",
        "unit": None,
        "src_epsg": None,
        "assume": True,
        "mixed": False,
        "target_epsg": 5703,
    }
    with pytest.raises(ValueError, match="no source vertical EPSG"):
        generator.build_pdal_pipeline(
            EXTENT_3857,
            ["dataset-a"],
            0.5,
            filterNoise=False,
            reclassify=False,
            savePointCloud=False,
            vertical_records=[record],
            target_epsg=5703,
        )


@pytest.mark.parametrize(
    "flag, reason",
    [("assume", "assumed"), ("mixed", "mixed")],
)
def test_build_pdal_pipeline_rejects_unverified_matching_target(
        generator, flag, reason):
    """Direct builder callers cannot bypass assumed/mixed rejection."""
    record = vertical_record(**{flag: True})

    with pytest.raises(RuntimeError, match=reason):
        generator.build_pdal_pipeline(
            EXTENT_3857,
            ["dataset-a"],
            0.5,
            filterNoise=False,
            reclassify=False,
            savePointCloud=False,
            vertical_records=[record],
            target_epsg=5703,
        )


def test_make_dem_pipeline_rejects_unverified_vertical_record(generator):
    """make_DEM_pipeline inherits the builder's unverified-record guard."""
    record = vertical_record(mixed=True, src_epsg=6641, kind="prvd02")

    with pytest.raises(RuntimeError, match="mixed"):
        generator.make_DEM_pipeline(
            EXTENT_3857,
            ["dataset-a"],
            pc_resolution=0.5,
            dem_resolution=0.5,
            vertical_records=[record],
            target_epsg=5703,
        )


def test_require_proj_grids_accepts_grids_split_across_search_path(
        generator, monkeypatch, tmp_path):
    """A grid is missing only when absent from every directory in PROJ_DATA."""
    from download_proj_grids import PROJ_GRIDS
    first = tmp_path / "first"
    second = tmp_path / "second"
    first.mkdir()
    second.mkdir()
    (first / "proj.db").touch()
    grid_names = list(PROJ_GRIDS)
    for grid_name in grid_names[:len(grid_names) // 2]:
        (first / grid_name).touch()
    for grid_name in grid_names[len(grid_names) // 2:]:
        (second / grid_name).touch()

    monkeypatch.setenv("PROJ_DATA", os.pathsep.join([str(first), str(second)]))
    generator.require_proj_grids()

    (second / grid_names[-1]).unlink()
    with pytest.raises(RuntimeError, match=grid_names[-1]):
        generator.require_proj_grids()


def test_require_proj_grids_raises_when_default_data_dir_fails(
        generator, monkeypatch):
    """A failure resolving PROJ's data directory must not pass startup."""
    import pyproj.datadir

    def fail():
        raise RuntimeError("PROJ data directory unavailable")

    monkeypatch.delenv("PROJ_DATA", raising=False)
    monkeypatch.delenv("PROJ_LIB", raising=False)
    monkeypatch.setattr(pyproj.datadir, "get_data_dir", fail)

    with pytest.raises(RuntimeError, match="could not resolve") as exc_info:
        generator.require_proj_grids()
    assert isinstance(exc_info.value.__cause__, RuntimeError)


def test_convertible_dataset_indices_fails_when_none_convertible(
        generator, monkeypatch):
    """If no source can reach the target datum, fail instead of an empty tile."""
    monkeypatch.setattr(
        generator,
        "_vertical_conversion_error",
        lambda src_srs, target_srs, sample_points_3857: RuntimeError(
            "no transformation"),
    )
    record = {"kind": "navd88", "src_epsg": 5703, "target_epsg": 5703}

    with pytest.raises(RuntimeError, match="cannot be converted"):
        generator._convertible_dataset_indices(
            ["navd88-dataset"], [record], 6641, logging.getLogger(__name__),
            generator._sample_points_3857(EXTENT_3857))


def test_build_pdal_pipeline_accepts_wkt_extent(generator):
    """A WKT AOI string is normalized before sampling its centroid/corners."""
    pipeline = generator.build_pdal_pipeline(
        EXTENT_3857.wkt,
        ["dataset-a"],
        0.65,
        filterNoise=False,
        reclassify=False,
        savePointCloud=False,
        vertical_records=[vertical_record()],
    )

    assert pipeline["pipeline"][0]["type"] == "readers.ept"


def test_build_pdal_pipeline_samples_extent_corners(
        generator, monkeypatch):
    """Coverage checks sample the centroid and all four extent corners."""
    captured = []

    def conversion_error(src_srs, target_srs, sample_points_3857):
        captured.extend(sample_points_3857)
        return None

    monkeypatch.setattr(generator, "_vertical_conversion_error", conversion_error)
    record = {
        "kind": "ngvd29",
        "unit": "m",
        "src_epsg": 7968,
        "assume": False,
        "mixed": False,
        "target_epsg": 5703,
    }
    generator.build_pdal_pipeline(
        EXTENT_3857,
        ["dataset-a"],
        0.5,
        filterNoise=False,
        reclassify=False,
        savePointCloud=False,
        vertical_records=[record],
        target_epsg=5703,
    )

    bounds = EXTENT_3857.bounds
    assert len(captured) == 5
    assert set(captured) == {
        (EXTENT_3857.centroid.x, EXTENT_3857.centroid.y),
        (bounds[0], bounds[1]),
        (bounds[0], bounds[3]),
        (bounds[2], bounds[1]),
        (bounds[2], bounds[3]),
    }


def test_build_pdal_pipeline_validates_egm2008_first_leg(
        generator, monkeypatch):
    """EGM2008 sources validate both grid conversion legs."""
    calls = []

    def conversion_error(src_srs, target_srs, sample_points_3857):
        calls.append((src_srs, target_srs))
        return None

    monkeypatch.setattr(generator, "_vertical_conversion_error", conversion_error)
    record = {
        "kind": "egm2008",
        "unit": "m",
        "src_epsg": 3855,
        "assume": False,
        "mixed": False,
        "target_epsg": 5703,
    }
    generator.build_pdal_pipeline(
        EXTENT_3857,
        ["dataset-a"],
        0.5,
        filterNoise=False,
        reclassify=False,
        savePointCloud=False,
        vertical_records=[record],
        target_epsg=5703,
    )

    assert ("EPSG:3857+3855", "EPSG:4979") in calls
    assert ("EPSG:4979", "EPSG:3857+5703") in calls


def test_build_pdal_pipeline_converts_ellipsoidal_to_egm2008(
        generator, monkeypatch):
    """EGM2008 fallback targets pull ellipsoidal heights through EPSG:4979."""
    monkeypatch.setattr(
        generator, "_vertical_conversion_error", lambda *args: None)
    record = {
        "kind": "ellipsoidal",
        "unit": "m",
        "src_epsg": None,
        "assume": False,
        "mixed": False,
        "target_epsg": 6640,
    }
    pipeline = generator.build_pdal_pipeline(
        EXTENT_3857,
        ["dataset-a"],
        0.5,
        filterNoise=False,
        reclassify=False,
        savePointCloud=False,
        vertical_records=[record],
        target_epsg=3855,
    )

    reprojections = [
        stage for stage in pipeline["pipeline"]
        if stage["type"] == "filters.reprojection"
    ]
    assert any(
        stage.get("in_srs") == "EPSG:4979"
        and stage.get("out_srs") == "EPSG:3857+3855"
        for stage in reprojections
    )


def test_get_3dep_data_passes_wkt_extent_to_pipeline(
        generator, monkeypatch, tmp_path):
    """get_3dep_data() uses its WKT expanded AOI without AttributeError."""
    monkeypatch.chdir(tmp_path)
    tile = generator.tile_to_aoi(18, 77030, 97566, expand_factor=1)
    dataset_geom = box(*tile.bounds)
    monkeypatch.setattr(generator, "names", ["dataset-a"])
    monkeypatch.setattr(generator, "geometries_GCS", [box(-74, 40, -73, 41)])
    monkeypatch.setattr(generator, "geometries_EPSG3857", [dataset_geom])
    monkeypatch.setattr(generator, "urls", ["dataset-a"])
    monkeypatch.setattr(generator, "num_points", [1000])
    monkeypatch.setattr(
        generator, "get_vertical_record",
        lambda name: vertical_record())
    captured = []

    def fake_pipeline(extent, *args, **kwargs):
        captured.append(extent)
        raise RuntimeError("stop after pipeline build")

    monkeypatch.setattr(generator, "build_pdal_pipeline", fake_pipeline)

    with pytest.raises(RuntimeError, match="stop after pipeline build"):
        generator.get_3dep_data(
            18, 77030, 97566, "mean", logging.getLogger("test"))
    assert len(captured) == 1
    assert isinstance(captured[0], str)
    assert captured[0].startswith("POLYGON")


def test_find_proj_db_supports_path_separated_directories(tmp_path):
    """Fixture lookup finds proj.db in a path-separated PROJ data list."""
    empty = tmp_path / "empty"
    empty.mkdir()
    first = tmp_path / "first"
    first.mkdir()
    second = tmp_path / "second"
    second.mkdir()
    (second / "proj.db").write_text("database")
    data_dir = os.pathsep.join([str(empty), str(first), str(second)])

    assert find_proj_db(data_dir) == second / "proj.db"


def test_metadata_comment_labels_egm2008_fallback(generator):
    """A last-resort EGM2008 tile names the global datum in its EXIF."""
    _, comment = generator._format_metadata_comment({
        "sources": [{
            "name": "PI_CNMI_hydroflattened_ellipsoid_2019",
            "num_points": 1000,
            "density_pts_m2": 1.2,
        }],
        "density_pts_m2": 1.2,
        "z_range": [10.0, 20.0],
        "z_median": 15.0,
        "vertical_epsg": 3855,
        "grid_method": "mean",
    })

    assert "- Vertical CRS: EGM2008 (EPSG:3855)" in comment


def test_get_3dep_data_falls_back_when_territory_target_is_unusable(
        generator, monkeypatch, tmp_path, caplog):
    """A failed territory target retries in NAVD88 when a source is usable."""
    monkeypatch.chdir(tmp_path)
    tile = generator.tile_to_aoi(18, 77030, 97566, expand_factor=1)
    dataset_geom = box(*tile.bounds)
    names = ["territory-source", "navd88-source"]
    records = {
        "territory-source": {
            "kind": "ellipsoidal", "src_epsg": None, "assume": False,
            "mixed": False, "target_epsg": 6641,
        },
        "navd88-source": {
            "kind": "navd88", "src_epsg": 5703, "assume": False,
            "mixed": False, "target_epsg": 5703,
        },
    }
    monkeypatch.setattr(generator, "names", names)
    monkeypatch.setattr(
        generator, "geometries_GCS",
        [box(-74, 40, -73, 41), box(-74, 40, -73, 41)])
    monkeypatch.setattr(
        generator, "geometries_EPSG3857", [dataset_geom, dataset_geom])
    monkeypatch.setattr(generator, "urls", names)
    monkeypatch.setattr(generator, "num_points", [1000, 2000])
    monkeypatch.setattr(generator, "get_vertical_record", records.get)
    monkeypatch.setattr(
        generator, "_vertical_conversion_error",
        lambda *args: RuntimeError("required grid unavailable"))
    captured = {}

    def fake_pipeline(extent, dataset_names, *args, **kwargs):
        captured["target_epsg"] = kwargs["target_epsg"]
        raise RuntimeError("stop after pipeline build")

    monkeypatch.setattr(generator, "build_pdal_pipeline", fake_pipeline)

    with caplog.at_level(logging.WARNING), pytest.raises(
            RuntimeError, match="stop after pipeline build"):
        generator.get_3dep_data(
            18, 77030, 97566, "mean", logging.getLogger("test"))

    assert captured["target_epsg"] == 5703
    assert "falling back to NAVD88" in caplog.text


def test_get_3dep_data_chooses_target_from_requested_tile_sources(
        generator, monkeypatch, tmp_path, caplog):
    """A buffer-only territory survey must not set the requested tile datum."""
    monkeypatch.chdir(tmp_path)
    original = generator.tile_to_aoi(18, 77030, 97566, expand_factor=0)
    expanded = generator.tile_to_aoi(
        18, 77030, 97566, expand_factor=generator.TILE_EXPANSION_FACTOR)
    tile_geom = box(*original.bounds)
    buffer_geom = box(
        expanded.bounds[0], expanded.bounds[1],
        (expanded.bounds[0] + original.bounds[0]) / 2,
        expanded.bounds[3])
    names = ["requested-navd88", "buffer-territory"]
    records = {
        "requested-navd88": {
            "kind": "navd88", "src_epsg": 5703, "assume": False,
            "mixed": False, "target_epsg": 5703,
        },
        "buffer-territory": {
            "kind": "prvd02", "src_epsg": 6641, "assume": False,
            "mixed": False, "target_epsg": 6641,
        },
    }
    monkeypatch.setattr(generator, "names", names)
    monkeypatch.setattr(
        generator, "geometries_GCS",
        [box(-74, 40, -73, 41), box(-74, 40, -73, 41)])
    monkeypatch.setattr(
        generator, "geometries_EPSG3857", [tile_geom, buffer_geom])
    monkeypatch.setattr(generator, "urls", names)
    monkeypatch.setattr(generator, "num_points", [1000, 2000])
    monkeypatch.setattr(generator, "get_vertical_record", records.get)
    monkeypatch.setattr(
        generator, "_vertical_conversion_error",
        lambda *args: RuntimeError("required grid unavailable"))
    captured = {}

    def fake_pipeline(extent, dataset_names, *args, **kwargs):
        captured["target_epsg"] = kwargs["target_epsg"]
        captured["datasets"] = dataset_names
        raise RuntimeError("stop after pipeline build")

    monkeypatch.setattr(generator, "build_pdal_pipeline", fake_pipeline)

    with caplog.at_level(logging.WARNING), pytest.raises(
            RuntimeError, match="stop after pipeline build"):
        generator.get_3dep_data(
            18, 77030, 97566, "mean", logging.getLogger("test"))

    assert captured["target_epsg"] == 5703
    assert captured["datasets"] == ["requested-navd88"]
    assert "Skipping dataset buffer-territory" in caplog.text


def test_get_3dep_data_ignores_boundary_touching_source_for_target(
        generator, monkeypatch, tmp_path, caplog):
    """A zero-area boundary touch must not suppress buffer-only fallback."""
    monkeypatch.chdir(tmp_path)
    original = generator.tile_to_aoi(18, 77030, 97566, expand_factor=0)
    expanded = generator.tile_to_aoi(
        18, 77030, 97566, expand_factor=generator.TILE_EXPANSION_FACTOR)
    x0, y0, x1, y1 = original.bounds
    ex0, ey0, _ex1, ey1 = expanded.bounds
    touching_geom = box(x1, y0, x1 + 1e-3, y1)
    buffer_geom = box(ex0, ey0, x0 - 1e-3, ey1)
    names = ["touching-territory", "buffer-navd88"]
    records = {
        "touching-territory": {
            "kind": "prvd02", "src_epsg": 6641, "assume": False,
            "mixed": False, "target_epsg": 6641,
        },
        "buffer-navd88": {
            "kind": "navd88", "src_epsg": 5703, "assume": False,
            "mixed": False, "target_epsg": 5703,
        },
    }
    monkeypatch.setattr(generator, "names", names)
    monkeypatch.setattr(
        generator, "geometries_GCS",
        [box(-74, 40, -73, 41), box(-74, 40, -73, 41)])
    monkeypatch.setattr(
        generator, "geometries_EPSG3857", [touching_geom, buffer_geom])
    monkeypatch.setattr(generator, "urls", names)
    monkeypatch.setattr(generator, "num_points", [1000, 2000])
    monkeypatch.setattr(generator, "get_vertical_record", records.get)
    monkeypatch.setattr(
        generator, "_vertical_conversion_error",
        lambda src, target, points: (
            RuntimeError("no real transformation")
            if src.endswith("+6641") else None))
    captured = {}

    def fake_pipeline(extent, dataset_names, *args, **kwargs):
        captured["target_epsg"] = kwargs["target_epsg"]
        captured["datasets"] = dataset_names
        raise RuntimeError("stop after pipeline build")

    monkeypatch.setattr(generator, "build_pdal_pipeline", fake_pipeline)

    with caplog.at_level(logging.WARNING), pytest.raises(
            RuntimeError, match="stop after pipeline build"):
        generator.get_3dep_data(
            18, 77030, 97566, "mean", logging.getLogger("test"))

    assert captured["target_epsg"] == 5703
    assert captured["datasets"] == ["buffer-navd88"]
    assert "Skipping dataset touching-territory" in caplog.text


def test_get_3dep_data_uses_egm2008_last_resort_for_ellipsoidal_tile(
        generator, monkeypatch, tmp_path, caplog):
    """Ellipsoidal-only CNMI tiles render in EGM2008 when local geoids fail."""
    monkeypatch.chdir(tmp_path)
    tile = generator.tile_to_aoi(19, 474446, 235323, expand_factor=1)
    dataset_geom = box(*tile.bounds)
    name = "PI_CNMI_hydroflattened_ellipsoid_2019"
    records = {
        name: {
            "kind": "ellipsoidal", "src_epsg": None, "assume": False,
            "mixed": False, "target_epsg": 6640,
        },
    }
    monkeypatch.setattr(generator, "names", [name])
    monkeypatch.setattr(generator, "geometries_GCS", [dataset_geom])
    monkeypatch.setattr(generator, "geometries_EPSG3857", [dataset_geom])
    monkeypatch.setattr(generator, "urls", [name])
    monkeypatch.setattr(generator, "num_points", [1000])
    monkeypatch.setattr(generator, "get_vertical_record", records.get)
    calls = []

    def conversion_error(src_srs, target_srs, sample_points_3857):
        calls.append((src_srs, target_srs))
        if (src_srs, target_srs) == ("EPSG:4979", "EPSG:3857+3855"):
            return None
        return RuntimeError("no local geoid coverage")

    monkeypatch.setattr(generator, "_vertical_conversion_error", conversion_error)
    captured = {}

    def fake_pipeline(extent, dataset_names, *args, **kwargs):
        captured["target_epsg"] = kwargs["target_epsg"]
        captured["datasets"] = dataset_names
        raise RuntimeError("stop after pipeline build")

    monkeypatch.setattr(generator, "build_pdal_pipeline", fake_pipeline)

    with caplog.at_level(logging.WARNING), pytest.raises(
            RuntimeError, match="stop after pipeline build"):
        generator.get_3dep_data(
            19, 474446, 235323, "mean", logging.getLogger("test"))

    assert captured == {"target_epsg": 3855, "datasets": [name]}
    assert ("EPSG:4979", "EPSG:3857+6640") in calls
    assert ("EPSG:4979", "EPSG:3857+5703") in calls
    assert ("EPSG:4979", "EPSG:3857+3855") in calls
    assert "using EGM2008 (EPSG:3855) as a last-resort datum" in caplog.text


def test_get_3dep_data_keeps_standard_datum_over_egm2008_fallback(
        generator, monkeypatch, tmp_path, caplog):
    """A convertible local source keeps the standard datum and skips EGM2008."""
    monkeypatch.chdir(tmp_path)
    tile = generator.tile_to_aoi(18, 77030, 97566, expand_factor=1)
    dataset_geom = box(*tile.bounds)
    names = ["territory-orthometric", "territory-ellipsoidal"]
    records = {
        "territory-orthometric": {
            "kind": "prvd02", "src_epsg": 6641, "assume": False,
            "mixed": False, "target_epsg": 6641,
        },
        "territory-ellipsoidal": {
            "kind": "ellipsoidal", "src_epsg": None, "assume": False,
            "mixed": False, "target_epsg": 6641,
        },
    }
    monkeypatch.setattr(generator, "names", names)
    monkeypatch.setattr(
        generator, "geometries_GCS", [dataset_geom, dataset_geom])
    monkeypatch.setattr(
        generator, "geometries_EPSG3857", [dataset_geom, dataset_geom])
    monkeypatch.setattr(generator, "urls", names)
    monkeypatch.setattr(generator, "num_points", [1000, 2000])
    monkeypatch.setattr(generator, "get_vertical_record", records.get)
    calls = []

    def conversion_error(src_srs, target_srs, sample_points_3857):
        calls.append((src_srs, target_srs))
        return RuntimeError("no local geoid coverage")

    monkeypatch.setattr(generator, "_vertical_conversion_error", conversion_error)
    captured = {}

    def fake_pipeline(extent, dataset_names, *args, **kwargs):
        captured["target_epsg"] = kwargs["target_epsg"]
        captured["datasets"] = dataset_names
        raise RuntimeError("stop after pipeline build")

    monkeypatch.setattr(generator, "build_pdal_pipeline", fake_pipeline)

    with caplog.at_level(logging.WARNING), pytest.raises(
            RuntimeError, match="stop after pipeline build"):
        generator.get_3dep_data(
            18, 77030, 97566, "mean", logging.getLogger("test"))

    assert captured == {
        "target_epsg": 6641,
        "datasets": ["territory-orthometric"],
    }
    assert not any(target_srs.endswith("+3855") for _, target_srs in calls)
    assert "using EGM2008" not in caplog.text
    assert "Skipping dataset territory-ellipsoidal" in caplog.text


def test_egm2008_fallback_does_not_convert_non_ellipsoidal_source(
        generator, monkeypatch, tmp_path, caplog):
    """A non-ellipsoidal datum cannot trigger the ellipsoidal EGM2008 fallback."""
    monkeypatch.chdir(tmp_path)
    tile = generator.tile_to_aoi(18, 77030, 97566, expand_factor=1)
    dataset_geom = box(*tile.bounds)
    name = "NGVD29-source"
    records = {
        name: {
            "kind": "ngvd29", "src_epsg": 5702, "assume": False,
            "mixed": False, "target_epsg": 5703,
        },
    }
    monkeypatch.setattr(generator, "names", [name])
    monkeypatch.setattr(generator, "geometries_GCS", [dataset_geom])
    monkeypatch.setattr(generator, "geometries_EPSG3857", [dataset_geom])
    monkeypatch.setattr(generator, "urls", [name])
    monkeypatch.setattr(generator, "num_points", [1000])
    monkeypatch.setattr(generator, "get_vertical_record", records.get)
    calls = []

    def conversion_error(src_srs, target_srs, sample_points_3857):
        calls.append((src_srs, target_srs))
        if target_srs.endswith("+3855"):
            return None
        return RuntimeError("no local geoid coverage")

    monkeypatch.setattr(generator, "_vertical_conversion_error", conversion_error)
    monkeypatch.setattr(
        generator, "build_pdal_pipeline",
        lambda *args, **kwargs: pytest.fail("pipeline should not be built"))

    with caplog.at_level(logging.WARNING), pytest.raises(
            RuntimeError, match="cannot be converted"):
        generator.get_3dep_data(
            18, 77030, 97566, "mean", logging.getLogger("test"))

    assert calls
    assert not any(target_srs.endswith("+3855") for _, target_srs in calls)
    assert "using EGM2008" not in caplog.text




@pytest.mark.parametrize("target_epsg", ["5703", None, 5703.0, True])
def test_load_vertical_index_rejects_non_integer_target_epsg(
        generator, tmp_path, target_epsg):
    """Malformed target EPSG values are rejected before serving tiles."""
    index_path = tmp_path / "vertical_index.json"
    index_path.write_text(json.dumps({
        "datasets": {"dataset-a": vertical_record(target_epsg=target_epsg)}
    }))

    with pytest.raises(ValueError, match="non-integer 'target_epsg'"):
        generator._load_vertical_index(index_path)


@pytest.mark.parametrize(
    "missing", ["kind", "unit", "src_epsg", "assume", "mixed", "note"])
def test_load_vertical_index_rejects_incomplete_record(
        generator, tmp_path, missing):
    """Catalogs missing fields needed by renderers/builders are rejected."""
    record = vertical_record()
    del record[missing]
    index_path = tmp_path / "vertical_index.json"
    index_path.write_text(json.dumps({"datasets": {"dataset-a": record}}))

    with pytest.raises(ValueError, match="missing fields"):
        generator._load_vertical_index(index_path)


def test_load_vertical_index_accepts_integer_target_epsg(generator, tmp_path):
    """A valid integer target EPSG loads from the vertical index."""
    datasets = {"dataset-a": vertical_record(target_epsg=6644)}
    index_path = tmp_path / "vertical_index.json"
    index_path.write_text(json.dumps({"datasets": datasets}))

    assert generator._load_vertical_index(index_path) == datasets


def test_load_vertical_index_rejects_known_record_without_source_epsg(
        generator, tmp_path):
    """A known non-ellipsoidal record needs a source datum to convert."""
    record = vertical_record(kind="navd88", src_epsg=None, assume=False)
    index_path = tmp_path / "vertical_index.json"
    index_path.write_text(json.dumps({"datasets": {"dataset-a": record}}))

    with pytest.raises(ValueError, match="no source EPSG"):
        generator._load_vertical_index(index_path)


def test_load_vertical_index_rejects_assumed_record_without_source_epsg(
        generator, tmp_path):
    """An assumed record cannot publish unverified heights under a target."""
    record = vertical_record(kind="unknown", src_epsg=None, assume=True)
    index_path = tmp_path / "vertical_index.json"
    index_path.write_text(json.dumps({"datasets": {"dataset-a": record}}))

    with pytest.raises(ValueError, match="no source EPSG"):
        generator._load_vertical_index(index_path)


def test_load_vertical_index_accepts_ellipsoidal_without_source_epsg(
        generator, tmp_path):
    """Ellipsoidal heights legitimately have no source vertical EPSG."""
    datasets = {
        "dataset-a": vertical_record(kind="ellipsoidal", src_epsg=None)
    }
    index_path = tmp_path / "vertical_index.json"
    index_path.write_text(json.dumps({"datasets": datasets}))

    assert generator._load_vertical_index(index_path) == datasets


def test_require_proj_grids_uses_only_proj_data_when_set(
        generator, monkeypatch, tmp_path):
    """PROJ_DATA controls grid lookup and an empty value is fatal."""
    proj_data = tmp_path / "proj-data"
    proj_data.mkdir()
    (proj_data / "proj.db").touch()
    from download_proj_grids import PROJ_GRIDS
    for grid_name in PROJ_GRIDS:
        (proj_data / grid_name).touch()
    proj_lib = tmp_path / "proj-lib"
    proj_lib.mkdir()
    (proj_lib / "proj.db").touch()
    for grid_name in PROJ_GRIDS:
        (proj_lib / grid_name).touch()

    monkeypatch.setenv("PROJ_DATA", str(proj_data))
    monkeypatch.setenv("PROJ_LIB", str(proj_lib))
    generator.require_proj_grids()

    monkeypatch.setenv("PROJ_DATA", "")
    with pytest.raises(RuntimeError, match="did not resolve to any directory"):
        generator.require_proj_grids()


def test_require_proj_grids_rejects_missing_proj_database(
        generator, monkeypatch, tmp_path):
    """A grid-only PROJ_DATA directory is rejected before transformations run."""
    proj_data = tmp_path / "proj-data"
    proj_data.mkdir()
    from download_proj_grids import PROJ_GRIDS
    for grid_name in PROJ_GRIDS:
        (proj_data / grid_name).touch()

    monkeypatch.setenv("PROJ_DATA", str(proj_data))
    with pytest.raises(RuntimeError, match="proj.db"):
        generator.require_proj_grids()


def test_require_proj_grids_falls_back_to_proj_lib_only_when_proj_data_unset(
        generator, monkeypatch, tmp_path):
    """PROJ_LIB is consulted only when PROJ_DATA is entirely unset."""
    proj_lib = tmp_path / "proj-lib"
    proj_lib.mkdir()
    (proj_lib / "proj.db").touch()
    from download_proj_grids import PROJ_GRIDS
    for grid_name in PROJ_GRIDS:
        (proj_lib / grid_name).touch()

    monkeypatch.delenv("PROJ_DATA", raising=False)
    monkeypatch.setenv("PROJ_LIB", str(proj_lib))
    generator.require_proj_grids()

    monkeypatch.setenv("PROJ_DATA", "")
    with pytest.raises(RuntimeError):
        generator.require_proj_grids()


def test_choose_target_epsg_weights_sources_by_covered_area(generator):
    """A small territory sliver must not outvote the survey covering the tile."""
    records = [
        {'target_epsg': 5703},
        {'target_epsg': 6641},
    ]

    assert generator.choose_target_epsg(records, [90.0, 10.0]) == 5703
    assert generator.choose_target_epsg(records, [10.0, 90.0]) == 6641


def test_choose_target_epsg_defaults_when_total_weight_is_zero(generator):
    """Zero-area weights must not select a datum through the EPSG tie-break."""
    records = [
        {'target_epsg': 5703},
        {'target_epsg': 6641},
    ]

    assert generator.choose_target_epsg(records, [0.0, 0.0]) == 5703
    assert generator.choose_target_epsg([{'target_epsg': 6641}], [0.0]) == 5703


def test_get_3dep_data_fails_when_conversion_drops_requested_coverage(
        generator, monkeypatch, tmp_path, caplog):
    """An unconvertible source covering the requested tile must not be skipped."""
    monkeypatch.chdir(tmp_path)
    original = generator.tile_to_aoi(18, 77030, 97566, expand_factor=0)
    expanded = generator.tile_to_aoi(
        18, 77030, 97566, expand_factor=generator.TILE_EXPANSION_FACTOR)
    x0, y0, x1, y1 = original.bounds
    split = x0 + (x1 - x0) * 0.6
    large_geom = box(x0, y0, split, y1)
    small_geom = box(split, y0, x1, y1)
    names = ["requested-navd88", "requested-unconvertible"]
    records = {
        "requested-navd88": {
            "kind": "navd88", "src_epsg": 5703, "assume": False,
            "mixed": False, "target_epsg": 5703,
        },
        "requested-unconvertible": {
            "kind": "prvd02", "src_epsg": 6641, "assume": False,
            "mixed": False, "target_epsg": 6641,
        },
    }
    monkeypatch.setattr(generator, "names", names)
    monkeypatch.setattr(
        generator, "geometries_GCS",
        [box(-74, 40, -73, 41), box(-74, 40, -73, 41)])
    monkeypatch.setattr(
        generator, "geometries_EPSG3857", [large_geom, small_geom])
    monkeypatch.setattr(generator, "urls", names)
    monkeypatch.setattr(generator, "num_points", [1000, 2000])
    monkeypatch.setattr(generator, "get_vertical_record", records.get)
    monkeypatch.setattr(
        generator, "_vertical_conversion_error",
        lambda src, target, points: (
            RuntimeError("required grid unavailable")
            if src.endswith("+6641") else None))

    with caplog.at_level(logging.WARNING), pytest.raises(
            RuntimeError, match="uncovered patch"):
        generator.get_3dep_data(
            18, 77030, 97566, "mean", logging.getLogger("test"))
    assert "Skipping dataset requested-unconvertible" in caplog.text


def test_metadata_comment_includes_vertical_epsg(generator):
    """Published tile statistics name the actual vertical reference."""
    n_datasets, comment = generator._format_metadata_comment({
        "sources": [{
            "name": "dataset-a",
            "num_points": 1000,
            "density_pts_m2": 1.2,
        }],
        "density_pts_m2": 1.2,
        "z_range": [10.0, 20.0],
        "z_median": 15.0,
        "vertical_epsg": 6641,
        "grid_method": "mean",
    })

    assert n_datasets == 1
    assert "- Vertical CRS: EPSG:6641" in comment
    assert "- Elevation Range:" in comment
