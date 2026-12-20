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


def test_seed_mpl_font_cache_copies_prebuilt_font_list(
    generator, monkeypatch, tmp_path
):
    prebuilt = tmp_path / "prebuilt"
    prebuilt.mkdir()
    font_list = prebuilt / "fontlist-v390.json"
    font_list.write_text('{"_version": 390}')
    target = tmp_path / "mplconfig"
    monkeypatch.setattr(generator, "_PREBUILT_MPL_FONTCACHE_DIR", str(prebuilt))
    monkeypatch.setenv("MPLCONFIGDIR", str(target))

    generator._seed_mpl_font_cache()

    assert (target / "fontlist-v390.json").read_text() == '{"_version": 390}'


def test_seed_mpl_font_cache_preserves_existing_font_list(
    generator, monkeypatch, tmp_path
):
    prebuilt = tmp_path / "prebuilt"
    prebuilt.mkdir()
    (prebuilt / "fontlist-v390.json").write_text('{"_version": 390}')
    target = tmp_path / "mplconfig"
    target.mkdir()
    existing = target / "fontlist-v390.json"
    existing.write_text('{"_version": 390, "local": true}')
    monkeypatch.setattr(generator, "_PREBUILT_MPL_FONTCACHE_DIR", str(prebuilt))
    monkeypatch.setenv("MPLCONFIGDIR", str(target))

    generator._seed_mpl_font_cache()

    assert existing.read_text() == '{"_version": 390, "local": true}'


def test_seed_mpl_font_cache_removes_partial_copy_on_failure(
    generator, monkeypatch, tmp_path
):
    """A failed copy leaves no partial font list or temp file behind."""
    prebuilt = tmp_path / "prebuilt"
    prebuilt.mkdir()
    (prebuilt / "fontlist-v390.json").write_text('{"_version": 390}')
    target = tmp_path / "mplconfig"
    monkeypatch.setattr(generator, "_PREBUILT_MPL_FONTCACHE_DIR", str(prebuilt))
    monkeypatch.setenv("MPLCONFIGDIR", str(target))

    def fail_copy(source, destination):
        with open(destination, "w", encoding="utf-8") as partial:
            partial.write('{"incomplete"')
        raise OSError("disk full")

    monkeypatch.setattr(generator.shutil, "copy2", fail_copy)

    generator._seed_mpl_font_cache()

    assert target.is_dir()
    assert list(target.iterdir()) == []


def test_seed_mpl_font_cache_does_not_replace_concurrent_font_list(
    generator, monkeypatch, tmp_path
):
    """A font list created during the copy wins over the prebuilt one."""
    prebuilt = tmp_path / "prebuilt"
    prebuilt.mkdir()
    (prebuilt / "fontlist-v390.json").write_text('{"_version": 390}')
    target = tmp_path / "mplconfig"
    monkeypatch.setattr(generator, "_PREBUILT_MPL_FONTCACHE_DIR", str(prebuilt))
    monkeypatch.setenv("MPLCONFIGDIR", str(target))
    existing = target / "fontlist-v390.json"
    original_copy = generator.shutil.copy2

    def copy_and_publish(source, destination):
        original_copy(source, destination)
        existing.write_text('{"_version": 390, "concurrent": true}')

    monkeypatch.setattr(generator.shutil, "copy2", copy_and_publish)

    generator._seed_mpl_font_cache()

    assert existing.read_text() == '{"_version": 390, "concurrent": true}'
    assert [path.name for path in target.iterdir()] == ["fontlist-v390.json"]


def test_mpl_cache_skips_private_root_when_default_is_usable(
    generator, monkeypatch, tmp_path
):
    """A usable default config dir does not touch the temp directory."""
    xdg_cache = tmp_path / "xdg-cache"
    default_config = tmp_path / "matplotlib"
    monkeypatch.setenv("XDG_CACHE_HOME", str(xdg_cache))
    monkeypatch.delenv("MPLCONFIGDIR", raising=False)
    monkeypatch.setattr(
        generator, "_default_mpl_config_dir", lambda: str(default_config)
    )

    def unexpected_private_root():
        raise AssertionError("_private_cache_root should not be called")

    monkeypatch.setattr(generator, "_private_cache_root", unexpected_private_root)

    generator._configure_mpl_cache_dirs()

    assert "MPLCONFIGDIR" not in generator.os.environ


def test_mpl_cache_creates_root_for_unusable_default(
    generator, monkeypatch, tmp_path
):
    """An unusable default config dir gets a writable fallback root."""
    xdg_cache = tmp_path / "xdg-cache"
    cache_root = tmp_path / "cache-root"
    default_config = tmp_path / "not-a-directory"
    default_config.write_text("file")
    monkeypatch.setenv("XDG_CACHE_HOME", str(xdg_cache))
    monkeypatch.delenv("MPLCONFIGDIR", raising=False)
    monkeypatch.setattr(
        generator, "_default_mpl_config_dir", lambda: str(default_config)
    )
    calls = []

    def private_root():
        calls.append(True)
        return str(cache_root)

    monkeypatch.setattr(generator, "_private_cache_root", private_root)

    generator._configure_mpl_cache_dirs()

    assert calls == [True]
    assert generator.os.environ["XDG_CACHE_HOME"] == str(xdg_cache)
    assert generator.os.environ["MPLCONFIGDIR"] == str(
        cache_root / "matplotlib"
    )


def test_mpl_cache_replaces_unusable_override(
    generator, monkeypatch, tmp_path
):
    """An unusable MPLCONFIGDIR is redirected to a writable seeded fallback."""
    prebuilt = tmp_path / "prebuilt"
    prebuilt.mkdir()
    (prebuilt / "fontlist-v390.json").write_text('{"_version": 390}')
    xdg_cache = tmp_path / "xdg-cache"
    cache_root = tmp_path / "cache-root"
    unusable = tmp_path / "not-a-directory"
    unusable.write_text("file")
    monkeypatch.setenv("XDG_CACHE_HOME", str(xdg_cache))
    monkeypatch.setenv("MPLCONFIGDIR", str(unusable))
    monkeypatch.setattr(generator, "_PREBUILT_MPL_FONTCACHE_DIR", str(prebuilt))
    monkeypatch.setattr(generator, "_private_cache_root", lambda: str(cache_root))

    generator._configure_mpl_cache_dirs()
    generator._seed_mpl_font_cache()

    fallback = cache_root / "matplotlib"
    assert generator.os.environ["MPLCONFIGDIR"] == str(fallback)
    assert (fallback / "fontlist-v390.json").read_text() == '{"_version": 390}'
    assert unusable.read_text() == "file"


def test_mpl_cache_preserves_usable_override(
    generator, monkeypatch, tmp_path
):
    """A writable MPLCONFIGDIR is left unchanged."""
    xdg_cache = tmp_path / "xdg-cache"
    override = tmp_path / "custom-mplconfig"
    override.mkdir()
    monkeypatch.setenv("XDG_CACHE_HOME", str(xdg_cache))
    monkeypatch.setenv("MPLCONFIGDIR", str(override))
    monkeypatch.setattr(
        generator,
        "_private_cache_root",
        lambda: (_ for _ in ()).throw(AssertionError("unexpected cache root")),
    )

    generator._configure_mpl_cache_dirs()

    assert generator.os.environ["MPLCONFIGDIR"] == str(override)


@pytest.mark.parametrize("kind", ["empty", "file"])
def test_mpl_cache_replaces_unusable_xdg_cache_home(
    generator, monkeypatch, tmp_path, kind
):
    """Empty or unusable XDG_CACHE_HOME values are replaced and seeded."""
    prebuilt = tmp_path / "prebuilt"
    prebuilt.mkdir()
    (prebuilt / "fontlist-v390.json").write_text('{"_version": 390}')
    cache_root = tmp_path / "cache-root"
    default_config = tmp_path / "default-mplconfig"
    if kind == "empty":
        monkeypatch.setenv("XDG_CACHE_HOME", "")
    else:
        unusable = tmp_path / "not-a-directory"
        unusable.write_text("file")
        monkeypatch.setenv("XDG_CACHE_HOME", str(unusable))
    monkeypatch.delenv("MPLCONFIGDIR", raising=False)
    monkeypatch.setattr(generator.sys, "platform", "linux")
    monkeypatch.setattr(
        generator, "_default_mpl_config_dir", lambda: str(default_config)
    )
    monkeypatch.setattr(generator, "_PREBUILT_MPL_FONTCACHE_DIR", str(prebuilt))
    monkeypatch.setattr(generator, "_private_cache_root", lambda: str(cache_root))

    generator._configure_mpl_cache_dirs()
    generator._seed_mpl_font_cache()

    assert generator.os.environ["XDG_CACHE_HOME"] == str(cache_root)
    assert "MPLCONFIGDIR" not in generator.os.environ
    assert (
        cache_root / "matplotlib" / "fontlist-v390.json"
    ).read_text() == '{"_version": 390}'


@pytest.mark.parametrize(
    ("platform_name", "use_xdg_override", "expected_relative"),
    [
        ("linux", True, "xdg/matplotlib"),
        ("linux", False, "home/.config/matplotlib"),
        ("freebsd", True, "xdg/matplotlib"),
        ("freebsd", False, "home/.config/matplotlib"),
        ("darwin", True, "home/.matplotlib"),
        ("win32", True, "home/.matplotlib"),
    ],
)
def test_default_mpl_config_dir_matches_matplotlib(
    generator, monkeypatch, tmp_path, platform_name, use_xdg_override,
    expected_relative,
):
    """The config dir probe follows Matplotlib's per-platform default."""
    home = tmp_path / "home"
    home.mkdir()
    xdg_config = tmp_path / "xdg"
    monkeypatch.setattr(generator.sys, "platform", platform_name)
    monkeypatch.setattr(generator.os.path, "expanduser", lambda path: str(home))
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setenv("APPDATA", str(tmp_path / "appdata"))
    if use_xdg_override:
        monkeypatch.setenv("XDG_CONFIG_HOME", str(xdg_config))

    assert generator._default_mpl_config_dir() == str(
        tmp_path / expected_relative
    )


def test_private_cache_root_rejects_unusable_matplotlib_child(
    generator, monkeypatch, tmp_path
):
    """A fixed root with a non-directory matplotlib child selects a fresh root."""
    temp_dir = tmp_path / "temp"
    temp_dir.mkdir()
    fixed_root = temp_dir / "usgs-lidar-tile-server"
    fixed_root.mkdir(mode=0o700)
    fixed_root.chmod(0o700)
    (fixed_root / "matplotlib").write_text("not a directory")
    fresh = tmp_path / "fresh-cache"
    calls = []

    def mkdtemp(prefix):
        calls.append(prefix)
        return str(fresh)

    monkeypatch.setattr(generator.tempfile, "gettempdir", lambda: str(temp_dir))
    monkeypatch.setattr(generator.tempfile, "mkdtemp", mkdtemp)

    assert generator._private_cache_root() == str(fresh)
    assert calls == ["usgs-lidar-tile-server-"]


def test_private_cache_root_rejects_nonwritable_fixed_root(
    generator, monkeypatch, tmp_path
):
    """os.access() must report the fixed root writable/searchable before reuse."""
    temp_dir = tmp_path / "temp"
    temp_dir.mkdir()
    fixed_root = temp_dir / "usgs-lidar-tile-server"
    fixed_root.mkdir(mode=0o700)
    fixed_root.chmod(0o700)
    (fixed_root / "matplotlib").mkdir()
    fresh = tmp_path / "fresh-cache"
    original_access = generator.os.access

    def fake_access(path, mode, *args, **kwargs):
        if generator.os.fspath(path) == str(fixed_root):
            return False
        return original_access(path, mode, *args, **kwargs)

    monkeypatch.setattr(generator.os, "access", fake_access)
    monkeypatch.setattr(generator.tempfile, "gettempdir", lambda: str(temp_dir))
    monkeypatch.setattr(generator.tempfile, "mkdtemp", lambda prefix: str(fresh))

    assert generator._private_cache_root() == str(fresh)


def test_private_cache_root_returns_none_when_temp_allocation_fails(
    generator, monkeypatch, tmp_path
):
    """A read-only temp filesystem must not fail module import."""
    temp_dir = tmp_path / "temp"
    temp_dir.mkdir()
    (temp_dir / "usgs-lidar-tile-server").write_text("not a directory")

    def fail_mkdtemp(prefix):
        raise OSError("read-only filesystem")

    monkeypatch.setattr(generator.tempfile, "gettempdir", lambda: str(temp_dir))
    monkeypatch.setattr(generator.tempfile, "mkdtemp", fail_mkdtemp)

    assert generator._private_cache_root() is None


def test_private_cache_root_uses_fresh_directory_on_windows(
    generator, monkeypatch, tmp_path
):
    """Windows never reuses the predictable fixed path in an untrusted temp dir."""
    temp_dir = tmp_path / "temp"
    temp_dir.mkdir()
    (temp_dir / "usgs-lidar-tile-server").mkdir()
    fresh = tmp_path / "fresh-windows-cache"
    calls = []

    def mkdtemp(prefix):
        calls.append(prefix)
        return str(fresh)

    monkeypatch.setattr(generator.os, "name", "nt")
    monkeypatch.setattr(generator.sys, "version_info", (3, 11, 10))
    monkeypatch.setattr(generator.tempfile, "gettempdir", lambda: str(temp_dir))
    monkeypatch.setattr(generator.tempfile, "mkdtemp", mkdtemp)

    assert generator._private_cache_root() == str(fresh)
    assert calls == ["usgs-lidar-tile-server-"]


def test_private_cache_root_windows_allocation_failure_returns_none(
    generator, monkeypatch
):
    """Windows temp allocation failure degrades gracefully."""
    def fail_mkdtemp(prefix):
        raise OSError("read-only filesystem")

    monkeypatch.setattr(generator.os, "name", "nt")
    monkeypatch.setattr(generator.sys, "version_info", (3, 11, 10))
    monkeypatch.setattr(generator.tempfile, "mkdtemp", fail_mkdtemp)

    assert generator._private_cache_root() is None


def test_mpl_cache_leaves_overrides_unset_when_no_root_is_available(
    generator, monkeypatch, tmp_path, caplog
):
    """A failed private-root allocation leaves both cache overrides unset."""
    default_config = tmp_path / "not-a-directory"
    default_config.write_text("file")
    monkeypatch.delenv("XDG_CACHE_HOME", raising=False)
    monkeypatch.delenv("MPLCONFIGDIR", raising=False)
    monkeypatch.setattr(
        generator, "_default_mpl_config_dir", lambda: str(default_config)
    )
    calls = []

    def no_private_root():
        calls.append(True)
        return None

    monkeypatch.setattr(generator, "_private_cache_root", no_private_root)

    generator._configure_mpl_cache_dirs()

    assert calls == [True, True]
    assert "XDG_CACHE_HOME" not in generator.os.environ
    assert "MPLCONFIGDIR" not in generator.os.environ
    assert "Could not create a writable matplotlib config dir" in caplog.text


@pytest.mark.parametrize(
    ("version", "expected_ok"),
    [
        ((3, 10, 14), False),
        ((3, 10, 15), True),
        ((3, 11, 9), False),
        ((3, 11, 10), True),
        ((3, 12, 3), False),
        ((3, 12, 4), True),
        ((3, 13, 0), True),
        ((3, 14, 0), True),
    ],
)
def test_private_cache_root_windows_requires_mkdtemp_acl_fix(
    generator, monkeypatch, tmp_path, version, expected_ok
):
    """Unpatched Windows Pythons cannot create a private mkdtemp directory."""
    fresh = tmp_path / "fresh-windows-cache"
    monkeypatch.setattr(generator.os, "name", "nt")
    monkeypatch.setattr(generator.sys, "version_info", version)
    monkeypatch.setattr(generator.tempfile, "mkdtemp", lambda prefix: str(fresh))
    if expected_ok:
        assert generator._private_cache_root() == str(fresh)
    else:
        with pytest.raises(RuntimeError, match="upgrade Python"):
            generator._private_cache_root()


def test_mpl_cache_clears_unusable_override_when_no_root_is_available(
    generator, monkeypatch, tmp_path, caplog
):
    """Failed private-root allocation must not leave a broken MPLCONFIGDIR."""
    unusable = tmp_path / "not-a-directory"
    unusable.write_text("file")
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "xdg-cache"))
    monkeypatch.setenv("MPLCONFIGDIR", str(unusable))
    monkeypatch.setattr(generator, "_private_cache_root", lambda: None)

    generator._configure_mpl_cache_dirs()

    assert "MPLCONFIGDIR" not in generator.os.environ
    assert "Could not create a writable matplotlib config dir" in caplog.text
