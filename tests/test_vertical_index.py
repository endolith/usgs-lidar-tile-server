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
    row = {"vert_datum_epsg": authority, "vertical_name": "", "vert_datum": ""}
    assert bvi.datum_family(row) == expected


def test_datum_family_authority_overrides_name_aliases():
    row = {
        "vert_datum_epsg": "5102",
        "vertical_name": "NAVD88 height",
        "vert_datum": "North American Vertical Datum 1988",
    }
    assert bvi.datum_family(row) == "NGVD29"


def test_classify_uses_authority_when_names_are_unknown():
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


def test_datum_family_still_matches_names_without_authority():
    row = {
        "vert_datum_epsg": "",
        "vertical_name": "NAVD88 height",
        "vert_datum": "North American Vertical Datum 1988",
    }
    assert bvi.datum_family(row) == "NAVD88"
