import json
import os

import pytest

import build_vertical_index as bvi


@pytest.mark.parametrize("authority, expected", [
    ("5030", "ELLIPSOIDAL"),
    ("5103", "NAVD88"),
    ("5102", "NGVD29"),
    ("1123", "PRVD02"),
    ("1124", "VIVD09"),
    ("1125", "ASVD02"),
    ("1126", "GUVD04"),
    ("1119", "NMVD03"),
    ("1027", "EGM2008"),
])
def test_datum_family_uses_declared_authority(authority, expected):
    """A declared VERT_DATUM authority selects its datum family."""
    row = {"vert_datum_epsg": authority, "vertical_name": "", "vert_datum": ""}
    assert bvi.datum_family(row) == expected


def test_datum_family_authority_overrides_name_aliases():
    """Declared authority takes precedence over conflicting datum names."""
    row = {
        "vert_datum_epsg": "5102",
        "vertical_name": "NAVD88 height",
        "vert_datum": "North American Vertical Datum 1988",
    }
    assert bvi.datum_family(row) == "NGVD29"


def test_classify_uses_authority_when_names_are_unknown():
    """An unlabelled authority still classifies a known vertical datum."""
    row = {
        "status": "ok",
        "vert_datum_epsg": "5102",
        "vertical_name": "unrecognised datum",
        "vert_datum": "UNKNOWN",
        "wkt": 'VERT_CS["unrecognised datum",UNIT["metre",1.0]]',
        "vertical_classes": ["NGVD29"],
    }
    record = bvi.classify(row)
    assert record["kind"] == "ngvd29"
    assert record["src_epsg"] == 7968
    assert record["unit"] == "m"
    assert record["assume"] is False


def test_classify_authority_overrides_ellipsoidal_name():
    """A NAVD88 authority stays NAVD88 even if the name says ellipsoid."""
    row = {
        "status": "ok",
        "vert_datum_epsg": "5103",
        "vertical_name": "Ellipsoid height",
        "vert_datum": "Ellipsoid",
        "wkt": 'VERT_CS["Ellipsoid height",UNIT["metre",1.0]]',
        "vertical_classes": ["NAVD88"],
    }
    record = bvi.classify(row)
    assert record["kind"] == "navd88"
    assert record["src_epsg"] == 5703
    assert record["assume"] is False


def test_datum_family_still_matches_names_without_authority():
    """Name aliases classify a datum when no authority code is available."""
    row = {
        "vert_datum_epsg": "",
        "vertical_name": "NAVD88 height",
        "vert_datum": "North American Vertical Datum 1988",
    }
    assert bvi.datum_family(row) == "NAVD88"


@pytest.mark.parametrize("authority, name, expected_kind, expected_epsg", [
    ("5103", "NAVD88 height", "navd88", 5703),
    ("5102", "NGVD29 height", "ngvd29", 7968),
])
def test_classify_known_datum_without_unit_uses_metre_epsg(
        authority, name, expected_kind, expected_epsg):
    """A known datum without a unit still maps to its metre EPSG code."""
    row = {
        "status": "ok",
        "vert_datum_epsg": authority,
        "vertical_name": name,
        "vert_datum": "",
        "wkt": f'VERT_CS["{name}"]',
        "vertical_classes": [name],
    }
    record = bvi.classify(row)
    assert record["kind"] == expected_kind
    assert record["unit"] is None
    assert record["src_epsg"] == expected_epsg
    assert record["assume"] is False


GUAM_ROW = {
    "name": "USGS_LPC_Guam",
    "status": "ok",
    "vert_datum_epsg": "1126",
    "vertical_name": "GUVD04 height",
    "vert_datum": "GUVD04",
    "wkt": 'VERT_CS["GUVD04 height",UNIT["metre",1.0]]',
    "vertical_classes": ["GUVD04"],
}


@pytest.mark.parametrize("classes, mixed", [
    (["NO_WKT"], False),
    (["NO_WKT", "NO_VERTICAL"], False),
    (["GUVD04", "NO_WKT"], False),
    (["GUVD04", "NAVD88", "NO_WKT"], True),
])
def test_classify_mixed_flag_ignores_missing_metadata(classes, mixed):
    """Missing WKT classes do not count as a second vertical datum."""
    assert bvi.classify(dict(GUAM_ROW, vertical_classes=classes))["mixed"] is mixed


def run_main(monkeypatch, survey_rows, out_path):
    survey_path = out_path.with_suffix(".jsonl")
    survey_path.write_text(
        "".join(json.dumps(row) + "\n" for row in survey_rows))
    monkeypatch.setattr(
        "sys.argv", ["build_vertical_index.py", str(survey_path), "--out",
                     str(out_path)])
    bvi.main()


def test_main_writes_world_readable_catalog(monkeypatch, tmp_path):
    """Atomic replacement keeps the catalog readable by the Lambda runtime."""
    if os.name == "nt":
        pytest.skip("POSIX permission bits are not represented on Windows")
    out_path = tmp_path / "vertical_index.json"

    run_main(monkeypatch, [GUAM_ROW], out_path)

    assert out_path.stat().st_mode & 0o777 == 0o644


def test_main_preserves_known_record_when_survey_lookup_fails(
        monkeypatch, tmp_path, capsys):
    """A failed rebuild keeps known records when the existing index has them."""
    out_path = tmp_path / "vertical_index.json"

    run_main(monkeypatch, [GUAM_ROW], out_path)
    first = json.loads(out_path.read_text())["datasets"]["USGS_LPC_Guam"]
    assert first["kind"] == "guvd04"
    assert first["src_epsg"] == 6644
    assert first["target_epsg"] == 6644
    assert first["assume"] is False

    failed_row = dict(GUAM_ROW, status="error")
    run_main(monkeypatch, [failed_row], out_path)
    second = json.loads(out_path.read_text())["datasets"]["USGS_LPC_Guam"]
    assert second == first
    err = capsys.readouterr().err
    assert "preserved known vertical datum for USGS_LPC_Guam" in err
    assert "preserved 1 known record(s)" in err


def test_main_replaces_assumed_record_with_known_lookup(
        monkeypatch, tmp_path):
    """A later successful survey replaces an earlier assumed record."""
    out_path = tmp_path / "vertical_index.json"

    failed_row = dict(GUAM_ROW, status="error")
    run_main(monkeypatch, [failed_row], out_path)
    first = json.loads(out_path.read_text())["datasets"]["USGS_LPC_Guam"]
    assert first["assume"] is True
    assert first["src_epsg"] == 5703

    run_main(monkeypatch, [GUAM_ROW], out_path)
    second = json.loads(out_path.read_text())["datasets"]["USGS_LPC_Guam"]
    assert second["kind"] == "guvd04"
    assert second["assume"] is False


def test_main_preserves_mixed_flag_when_known_record_is_kept(
        monkeypatch, tmp_path):
    """Keeping a known datum still records newly detected mixed classes."""
    out_path = tmp_path / "vertical_index.json"
    run_main(monkeypatch, [GUAM_ROW], out_path)

    mixed_row = dict(
        GUAM_ROW,
        vert_datum_epsg="",
        vertical_name="",
        vert_datum="",
        wkt="",
        vertical_classes=["GUVD04", "NAVD88"],
    )
    run_main(monkeypatch, [mixed_row], out_path)

    record = json.loads(out_path.read_text())["datasets"]["USGS_LPC_Guam"]
    assert record["kind"] == "guvd04"
    assert record["assume"] is False
    assert record["mixed"] is True


def test_main_ok_row_clears_stale_mixed_flag(monkeypatch, tmp_path):
    """A successful row with usable single-datum evidence clears an old flag."""
    out_path = tmp_path / "vertical_index.json"
    run_main(monkeypatch, [GUAM_ROW], out_path)
    index = json.loads(out_path.read_text())
    index["datasets"]["USGS_LPC_Guam"]["mixed"] = True
    out_path.write_text(json.dumps(index))

    run_main(
        monkeypatch,
        [dict(GUAM_ROW, vert_datum_epsg="",
              vertical_name="Local Mean Sea Level",
              vert_datum="Local Mean Sea Level",
              wkt='VERT_CS["LMSL height",UNIT["metre",1.0]]',
              vertical_classes=["LMSL"])],
        out_path,
    )

    record = json.loads(out_path.read_text())["datasets"]["USGS_LPC_Guam"]
    assert record["kind"] == "guvd04"
    assert record["mixed"] is False


def test_main_missing_wkt_keeps_stale_mixed_flag(monkeypatch, tmp_path):
    """A successful row without usable metadata preserves the mixed flag."""
    out_path = tmp_path / "vertical_index.json"
    run_main(monkeypatch, [GUAM_ROW], out_path)
    index = json.loads(out_path.read_text())
    index["datasets"]["USGS_LPC_Guam"]["mixed"] = True
    out_path.write_text(json.dumps(index))

    run_main(
        monkeypatch,
        [dict(GUAM_ROW, vert_datum_epsg="", vertical_name="", vert_datum="",
              wkt="", vertical_classes=["NO_WKT"])],
        out_path,
    )

    record = json.loads(out_path.read_text())["datasets"]["USGS_LPC_Guam"]
    assert record["kind"] == "guvd04"
    assert record["mixed"] is True


def test_main_failed_row_without_classes_keeps_previous_mixed_flag(
        monkeypatch, tmp_path):
    """A failed lookup with no class evidence preserves the old mixed flag."""
    out_path = tmp_path / "vertical_index.json"
    run_main(monkeypatch, [GUAM_ROW], out_path)
    index = json.loads(out_path.read_text())
    index["datasets"]["USGS_LPC_Guam"]["mixed"] = True
    out_path.write_text(json.dumps(index))

    run_main(
        monkeypatch,
        [dict(GUAM_ROW, status="error", wkt="", vertical_classes=[])],
        out_path,
    )

    record = json.loads(out_path.read_text())["datasets"]["USGS_LPC_Guam"]
    assert record["mixed"] is True


def test_main_reports_incoming_assumption_note_when_preserving(
        monkeypatch, tmp_path, capsys):
    """The preservation message describes the incoming survey result."""
    out_path = tmp_path / "vertical_index.json"
    run_main(monkeypatch, [GUAM_ROW], out_path)

    run_main(
        monkeypatch,
        [dict(GUAM_ROW, vert_datum_epsg="", vertical_name="", vert_datum="",
              wkt="", vertical_classes=[])],
        out_path,
    )

    assert "survey now reports assumption: 'datum unknown" in (
        capsys.readouterr().err)


def test_main_preserves_omitted_existing_datasets(monkeypatch, tmp_path, capsys):
    """A partial survey keeps existing records for omitted datasets."""
    out_path = tmp_path / "vertical_index.json"
    run_main(monkeypatch, [GUAM_ROW], out_path)
    original = json.loads(out_path.read_text())["datasets"]["USGS_LPC_Guam"]

    other_row = dict(GUAM_ROW, name="USGS_LPC_Other_2020")
    run_main(monkeypatch, [other_row], out_path)

    datasets = json.loads(out_path.read_text())["datasets"]
    assert datasets["USGS_LPC_Guam"] == original
    assert "USGS_LPC_Other_2020" in datasets
    assert "omitted from survey" in capsys.readouterr().err


def test_main_keeps_existing_index_when_replace_fails(monkeypatch, tmp_path):
    """A failed atomic replace leaves the previous catalog intact."""
    out_path = tmp_path / "vertical_index.json"
    run_main(monkeypatch, [GUAM_ROW], out_path)
    before = out_path.read_text()

    def fail_replace(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(bvi.os, "replace", fail_replace)
    with pytest.raises(OSError, match="disk full"):
        run_main(monkeypatch, [GUAM_ROW], out_path)

    assert out_path.read_text() == before
    assert list(tmp_path.glob(".vertical_index.json.*.tmp")) == []


def test_main_rejects_malformed_preserved_record_before_rebuild(
        monkeypatch, tmp_path):
    """A malformed baseline record fails with its name and stays untouched."""
    out_path = tmp_path / "vertical_index.json"
    malformed = {
        "datasets": {
            "bad-dataset": {"target_epsg": 5703},
        }
    }
    out_path.write_text(json.dumps(malformed))

    with pytest.raises(SystemExit, match="bad-dataset.*missing fields"):
        run_main(monkeypatch, [GUAM_ROW], out_path)

    assert out_path.read_text() == json.dumps(malformed)


def test_build_index_preserves_known_duplicate_survey_row():
    """A repeated failed row cannot replace a known datum from the same file."""
    failed = dict(
        GUAM_ROW,
        status="error",
        vert_datum_epsg="",
        vertical_name="",
        vert_datum="",
        wkt="",
        vertical_classes=[],
    )

    index, counts, preserved = bvi.build_index([GUAM_ROW, failed])

    record = index["datasets"]["USGS_LPC_Guam"]
    assert record["kind"] == "guvd04"
    assert record["assume"] is False
    assert [name for name, _ in preserved] == ["USGS_LPC_Guam"]
    assert index["_meta"]["n_datasets"] == 1
    assert sum(counts.values()) == 1
    assert counts == {
        (record["kind"], record["unit"], record["assume"]): 1,
    }
