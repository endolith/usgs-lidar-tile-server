import time

import pytest

import build_vertical_index as bvi
import survey_vertical_crs as svc


def test_survey_names_preserves_input_order(monkeypatch):
    """Parallel survey output stays aligned with the requested name order."""
    def fake_survey(name):
        if name == "first":
            time.sleep(0.05)
        return {"name": name}

    monkeypatch.setattr(svc, "survey_dataset", fake_survey)

    rows = svc.survey_names(["first", "second", "third"], workers=3)

    assert [row["name"] for row in rows] == ["first", "second", "third"]


@pytest.mark.parametrize("wkt, expected", [
    ('VERT_CS["NAVD88 height",VERT_DATUM["NAVD88",5103]]', "NAVD88"),
    ('VERT_CS["NGVD29 height",VERT_DATUM["NGVD29",5102]]', "NGVD29"),
    ('VERT_CS["Puerto Rico Vertical Datum of 2002",'
     'VERT_DATUM["PRVD02",1123]]', "PRVD02"),
    ('VERT_CS["Guam Vertical Datum of 2004",'
     'VERT_DATUM["GUVD04",1126]]', "GUVD04"),
    ('VERT_CS["American Samoa Vertical Datum of 2002",'
     'VERT_DATUM["ASVD02",1125]]', "ASVD02"),
    ('VERT_CS["Northern Marianas Vertical Datum of 2003",'
     'VERT_DATUM["NMVD03",1119]]', "NMVD03"),
    ('VERT_CS["Virgin Islands Vertical Datum of 2009",'
     'VERT_DATUM["VIVD09",1124]]', "VIVD09"),
    ('VERT_CS["EGM2008 height",VERT_DATUM["EGM2008",1027]]', "EGM2008"),
    ('VERT_CS["Ellipsoid",VERT_DATUM["Ellipsoid",5030]]',
     "ELLIPSOIDAL"),
])
def test_survey_classification_matches_index_families(wkt, expected):
    """The survey and builder share datum-family names for known WKTs."""
    assert svc.classify(wkt) == expected
    assert bvi.datum_family({
        "vert_datum_epsg": "",
        "vertical_name": expected,
        "vert_datum": expected,
    }) == expected


def test_survey_uses_shared_name_aliases_without_authority():
    """Name aliases classify a datum when the WKT has no authority code."""
    wkt = 'VERT_CS["Guam",VERT_DATUM["Unknown",5100]]'
    assert svc.classify(wkt) == "GUVD04"
    assert bvi.datum_family({
        "vert_datum_epsg": "",
        "vertical_name": "Guam",
        "vert_datum": "Unknown",
    }) == "GUVD04"
