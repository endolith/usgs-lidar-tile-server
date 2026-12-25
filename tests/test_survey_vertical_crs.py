import json
import threading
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


def test_survey_names_bounds_total_time_and_marks_unfinished_rows(monkeypatch):
    """Unfinished rows become timeout failures at the overall deadline."""
    release = threading.Event()

    def fake_survey(name, timeout=None, deadline=None):
        if name == "slow":
            release.wait(2)
        return {"name": name, "status": "ok"}

    monkeypatch.setattr(svc, "survey_dataset", fake_survey)
    started = time.monotonic()
    try:
        rows = svc.survey_names(["slow", "fast"], workers=2, timeout=0.5)
    finally:
        release.set()

    assert time.monotonic() - started < 1.5
    assert [row["name"] for row in rows] == ["slow", "fast"]
    assert rows[0]["status"] == "timeout"
    assert "deadline" in rows[0]["error"]
    assert rows[1]["status"] == "ok"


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


def test_survey_classification_keeps_unresolved_authorities_distinct():
    """Different unresolved authority codes are not collapsed together."""
    wkt_5101 = (
        'VERT_CS["Unknown",VERT_DATUM["Unknown",5101,'
        'AUTHORITY["EPSG","5101"]]]'
    )
    wkt_5104 = (
        'VERT_CS["Unknown",VERT_DATUM["Unknown",5104,'
        'AUTHORITY["EPSG","5104"]]]'
    )

    assert svc.classify(wkt_5101) != svc.classify(wkt_5104)
    assert svc.classify(wkt_5101) == svc.classify(wkt_5101)


def test_survey_dataset_reports_mixed_distinct_unresolved_authorities(
        monkeypatch):
    """survey_dataset keeps both unresolved authorities as mixed classes."""
    wkts = [
        'VERT_CS["Unknown",VERT_DATUM["Unknown",5101,'
        'AUTHORITY["EPSG","5101"]]]',
        'VERT_CS["Unknown",VERT_DATUM["Unknown",5104,'
        'AUTHORITY["EPSG","5104"]]]',
    ]

    def fake_get(url, timeout=None):
        if "list-type=2" in url:
            return FakeResponse(
                text="<ListBucketResult><Key>foo/ept-sources/0.json"
                     "</Key></ListBucketResult>")
        return FakeResponse(payload={
            "layers": {"0": {
                "readers.las": {
                    "comp_spatialreference": wkts[0]},
                "readers.las_1": {
                    "comp_spatialreference": wkts[1]},
            }}
        })

    monkeypatch.setattr(svc.S, "get", fake_get)

    row = svc.survey_dataset("foo")

    assert row["status"] == "ok"
    assert len(row["vertical_classes"]) == 2
    assert row["vertical_class"].startswith("MIXED:")
    record = bvi.classify(row)
    assert record["mixed"] is True


def test_survey_dataset_prefers_recognized_datum_for_representative_wkt(
        monkeypatch):
    """Representative fields come from a recognized datum before OTHER."""
    unknown = (
        'VERT_CS["Unknown",VERT_DATUM["Unknown",5101,'
        'AUTHORITY["EPSG","5101"]]]'
    )
    ngvd29 = 'VERT_CS["NGVD29 height",VERT_DATUM["NGVD29",5102]]'

    def fake_get(url, timeout=None):
        if "list-type=2" in url:
            return FakeResponse(
                text="<ListBucketResult><Key>foo/ept-sources/0.json"
                     "</Key></ListBucketResult>")
        return FakeResponse(payload={
            "layers": {
                "0": {
                    "readers.las": {"comp_spatialreference": unknown},
                },
                "1": {
                    "readers.las": {"comp_spatialreference": ngvd29},
                },
            }
        })

    monkeypatch.setattr(svc.S, "get", fake_get)

    row = svc.survey_dataset("foo")

    assert row["status"] == "ok"
    assert row["wkt"] == ngvd29
    assert row["vert_datum"] == "NGVD29"
    assert row["vertical_classes"] == ["NGVD29", "OTHER:epsg5101"]
    assert row["vertical_class"].startswith("MIXED:")


def test_survey_dataset_collects_all_paginated_metadata_chunks(monkeypatch):
    """Classes come from every metadata chunk, including later listing pages."""
    calls = []
    wkts = {
        "0.json": 'VERT_CS["NAVD88 height",VERT_DATUM["NAVD88",5103]]',
        "100.json": 'VERT_CS["NGVD29 height",VERT_DATUM["NGVD29",5102]]',
    }

    def fake_get(url, timeout=None):
        calls.append(url)
        if "continuation-token=tok%2Bnext" in url:
            return FakeResponse(
                text="<ListBucketResult><Key>foo/ept-sources/100.json"
                     "</Key></ListBucketResult>")
        if "list-type=2" in url:
            return FakeResponse(
                text="<ListBucketResult><Key>foo/ept-sources/0.json</Key>"
                     "<NextContinuationToken>tok+next"
                     "</NextContinuationToken></ListBucketResult>")
        for name, wkt in wkts.items():
            if url.endswith("/" + name):
                return FakeResponse(payload={
                    "entries": [{"metadata": {
                        "comp_spatialreference": wkt}}]
                })
        raise AssertionError(url)

    monkeypatch.setattr(svc.S, "get", fake_get)

    row = svc.survey_dataset("foo")

    assert row["status"] == "ok"
    assert row["n_entries"] == 2
    assert row["vertical_classes"] == ["NAVD88", "NGVD29"]
    assert row["vertical_class"].startswith("MIXED:")
    assert any("continuation-token=tok%2Bnext" in url for url in calls)
    assert bvi.classify(row)["mixed"] is True


def test_collect_wkts_finds_nested_metadata_wkts():
    """Manifest metadata can nest comp_spatialreference in lists/dicts."""
    metadata = {
        "manifest": {
            "entries": [
                {"comp_spatialreference": "WKT_A"},
                {"nested": {"comp_spatialreference": "WKT_B"}},
            ]
        }
    }

    assert svc.collect_wkts(metadata) == ["WKT_A", "WKT_B"]


class FakeResponse:
    def __init__(self, status_code=200, text="", payload=None, json_error=None):
        self.status_code = status_code
        self.text = text
        self._payload = payload
        self._json_error = json_error

    def json(self):
        if self._json_error is not None:
            raise self._json_error
        return self._payload


def test_survey_deadline_stops_listing_and_metadata_requests(monkeypatch):
    """Expired deadlines stop further listing pages and chunk downloads."""
    class Clock:
        now = 10.0

        def monotonic(self):
            return self.now

    clock = Clock()
    monkeypatch.setattr(svc, "time", clock)
    monkeypatch.setattr(
        svc.S, "get", lambda *args, **kwargs: pytest.fail("request issued"))

    assert svc.source_metadata_keys("foo", deadline=10.0) == (None, "timeout")

    calls = []
    timeouts = []

    def fake_get(url, timeout=None):
        calls.append(url)
        timeouts.append(timeout)
        clock.now += 1
        return FakeResponse(payload={"entries": [{"metadata": {
            "comp_spatialreference": (
                'VERT_CS["NAVD88 height",VERT_DATUM["NAVD88",5103]]')
        }}]})

    monkeypatch.setattr(
        svc, "source_metadata_keys",
        lambda name, timeout=svc.TIMEOUT, deadline=None: (
            ["foo/ept-sources/0.json", "foo/ept-sources/1.json"], None))
    monkeypatch.setattr(svc.S, "get", fake_get)

    row = svc.survey_dataset("foo", timeout=30, deadline=10.5)

    assert row["status"] == "timeout"
    assert "deadline" in row["error"]
    assert len(calls) == 1
    assert timeouts == [0.5]


def test_survey_dataset_parses_nested_wkt_and_declared_authority(monkeypatch):
    """survey_dataset() collects metadata and extracts nested WKT data."""
    calls = []
    wkt = (
        'COMPD_CS["NAD83 + GUVD04",'
        'VERT_CS["Guam Vertical Datum of 2004",'
        'VERT_DATUM["Guam",5100,AUTHORITY["EPSG","1126"]]]]'
    )

    def fake_get(url, timeout=None):
        calls.append(url)
        if "list-type=2" in url:
            return FakeResponse(
                text="<ListBucketResult><Key>foo/ept-sources/0.json"
                     "</Key></ListBucketResult>")
        return FakeResponse(payload={
            "layers": {"0": {
                "readers.las": {"comp_spatialreference": wkt}}}
        })

    monkeypatch.setattr(svc.S, "get", fake_get)

    row = svc.survey_dataset("foo")

    assert row["status"] == "ok"
    assert row["vertical_classes"] == ["GUVD04"]
    assert row["vert_datum_epsg"] == "1126"
    assert row["wkt"] == wkt
    assert any("foo/ept-sources/0.json" in url for url in calls)


def test_survey_dataset_selects_wkt_with_vertical_metadata(monkeypatch):
    """A horizontal-only first chunk does not hide a later vertical datum."""
    horizontal = 'PROJCS["NAD83 / UTM zone 15N",AUTHORITY["EPSG","26915"]]'
    vertical = (
        'COMPD_CS["NAD83 + NGVD29",PROJCS["NAD83 / UTM zone 15N"],'
        'VERT_CS["NGVD29 height",VERT_DATUM["NGVD29",5102]]]'
    )
    wkts = {"0.json": horizontal, "100.json": vertical}

    def fake_get(url, timeout=None):
        if "list-type=2" in url:
            return FakeResponse(
                text="<ListBucketResult>"
                     "<Key>foo/ept-sources/0.json</Key>"
                     "<Key>foo/ept-sources/100.json</Key>"
                     "</ListBucketResult>")
        for name, wkt in wkts.items():
            if url.endswith("/" + name):
                return FakeResponse(payload={
                    "entries": [{"metadata": {
                        "comp_spatialreference": wkt}}]
                })
        raise AssertionError(url)

    monkeypatch.setattr(svc.S, "get", fake_get)

    row = svc.survey_dataset("foo")

    assert row["status"] == "ok"
    assert row["wkt"] == vertical
    assert row["vertical_name"] == "NGVD29 height"
    assert row["vert_datum"] == "NGVD29"
    assert row["vert_datum_code"] == "5102"
    assert row["vertical_classes"] == sorted(["NO_VERTICAL", "NGVD29"])


@pytest.mark.parametrize("response_status, expected", [(503, "list 503")])
def test_survey_dataset_reports_list_http_failure(
        monkeypatch, response_status, expected):
    """A failed source-list HTTP response produces an error status row."""
    monkeypatch.setattr(
        svc.S, "get",
        lambda url, timeout=None: FakeResponse(status_code=response_status))

    row = svc.survey_dataset("foo")

    assert row["status"] == expected


def test_survey_dataset_reports_metadata_http_failure(monkeypatch):
    """A failed metadata HTTP response produces an error status row."""
    def fake_get(url, timeout=None):
        if "list-type=2" in url:
            return FakeResponse(
                text="<ListBucketResult><Key>foo/ept-sources/0.json"
                     "</Key></ListBucketResult>")
        return FakeResponse(status_code=500)

    monkeypatch.setattr(svc.S, "get", fake_get)

    row = svc.survey_dataset("foo")

    assert row["status"] == "get 500"


def test_survey_dataset_reports_json_decode_failure(monkeypatch):
    """Malformed metadata JSON becomes an error row, not an exception."""
    def fake_get(url, timeout=None):
        if "list-type=2" in url:
            return FakeResponse(
                text="<ListBucketResult><Key>foo/ept-sources/0.json"
                     "</Key></ListBucketResult>")
        return FakeResponse(
            json_error=json.JSONDecodeError("bad json", "", 0))

    monkeypatch.setattr(svc.S, "get", fake_get)

    row = svc.survey_dataset("foo")

    assert row["status"] == "error"
    assert "JSONDecodeError" in row["error"]
