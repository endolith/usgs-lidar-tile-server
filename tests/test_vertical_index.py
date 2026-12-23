import json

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


def run_main(monkeypatch, survey_rows, out_path):
    survey_path = out_path.with_suffix(".jsonl")
    survey_path.write_text(
        "".join(json.dumps(row) + "\n" for row in survey_rows))
    monkeypatch.setattr(
        "sys.argv", ["build_vertical_index.py", str(survey_path), "--out",
                     str(out_path)])
    bvi.main()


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

    run_main(monkeypatch, [GUAM_ROW], out_path)
    second = json.loads(out_path.read_text())["datasets"]["USGS_LPC_Guam"]
    assert second["kind"] == "guvd04"
    assert second["assume"] is False
