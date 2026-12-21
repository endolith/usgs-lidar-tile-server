"""Survey the vertical CRS of every 3DEP EPT dataset.

For each dataset in resources.geojson, fetch one ept-sources/*.json (the per-LAZ
sidecar written by the EPT converter) and read
metadata["readers.las"]["comp_spatialreference"]. That WKT is the only place the
source vertical datum survives; ept.json itself only carries srs.horizontal.

Usage:
    python survey_vertical_crs.py [--limit N] [--workers N] [--out FILE]

Writes JSON lines (one per dataset) and prints a summary of vertical datums.

The USGS Web Enabled Spatial Metadata (WESM) index and NOAA's U.S. Interagency
Elevation Inventory (USIEI) are not used here: they describe projects, not the
vertical CRS of each published EPT/LAZ file, and their datums sometimes
contradict the EPT metadata (see README, "Vertical Datums", and
https://www.usgs.gov/3d-elevation-program/3dep-spatial-metadata).
"""
import argparse
import concurrent.futures as cf
import json
import re
import sys

import requests

BASE = "https://s3-us-west-2.amazonaws.com/usgs-lidar-public"
S3 = "https://s3-us-west-2.amazonaws.com"
LIST = S3 + "/usgs-lidar-public?list-type=2&prefix={prefix}&max-keys=20"
TIMEOUT = 30
S = requests.Session()
S.headers["User-Agent"] = "usgs-lidar-tile-server/vertical-crs-survey"

VERT_CS = re.compile(r'VERT_CS\[\s*"([^"]*)"', re.I)
VERT_DATUM = re.compile(
    r'VERT_DATUM\[\s*"([^"]*)"\s*,\s*(\d+)\s*(?:,\s*AUTHORITY\[\s*"EPSG"\s*,\s*"(\d+)"\s*\])?',
    re.I,
)
COMPD = re.compile(r'COMPD_CS\[\s*"([^"]*)"', re.I)
AUTH_EPSG = re.compile(r'AUTHORITY\[\s*"EPSG"\s*,\s*"(\d+)"\s*\]', re.I)


def first_source_key(name):
    prefix = f"{name}/ept-sources/"
    r = S.get(LIST.format(prefix=prefix), timeout=TIMEOUT)
    if r.status_code != 200:
        return None, f"list {r.status_code}"
    keys = re.findall(r"<Key>([^<]+)</Key>", r.text)
    js = [k for k in keys if k.endswith(".json")]
    if not js:
        return None, "no json"
    return js[0], None


def collect_wkts(obj):
    """Find every comp_spatialreference value in a manifest or single metadata doc."""
    found = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k == "comp_spatialreference" and isinstance(v, str) and v:
                found.append(v)
            elif isinstance(v, (dict, list)):
                found.extend(collect_wkts(v))
    elif isinstance(obj, list):
        for v in obj:
            found.extend(collect_wkts(v))
    return found


def norm(text):
    return re.sub(r'[^a-z0-9]', '', (text or '').lower())


def classify(wkt):
    if not wkt:
        return "NO_WKT"
    if not re.search(r"VERT_CS\[", wkt, re.I) and not COMPD.search(wkt):
        return "NO_VERTICAL"
    vname = VERT_CS.search(wkt)
    vname = vname.group(1) if vname else ""
    m = VERT_DATUM.search(wkt)
    dname, dauth = (m.group(1), m.group(3)) if m else ("", "")
    blob = (vname + " " + dname).lower()
    normalized = norm(blob)
    identity = norm(dname)
    if not identity or identity == "unknown":
        identity = norm(vname)
        if identity == "unknown":
            identity = ""
    if "ellipsoid" in normalized or dauth == "5030":
        return "ELLIPSOIDAL"
    if (dauth == "5103" or "navd88" in normalized
            or "northamericanverticaldatum1988" in normalized):
        return "NAVD88"
    if (dauth == "5102" or "ngvd29" in normalized
            or "nationalgeodeticverticaldatum1929" in normalized):
        return "NGVD29"
    if (dauth == "1123" or "prvd02" in normalized
            or "puertoricoverticaldatum" in normalized):
        return "PRVD02"
    if (dauth == "1126" or "guvd" in normalized
            or "guamverticaldatum" in normalized):
        return "GUVD04"
    if (dauth == "1125" or "asvd" in normalized
            or "samoaverticaldatum" in normalized):
        return "ASVD02"
    if (dauth == "1119" or "nmvd" in normalized
            or "northernmarianasverticaldatum" in normalized):
        return "NMVD03"
    if (dauth == "1124" or "vivd" in normalized
            or "virginislandsverticaldatum" in normalized):
        return "VIVD09"
    if dauth == "1027" or "egm2008" in normalized:
        return "EGM2008"
    return f"OTHER:{identity}" if identity else "OTHER"


def survey_dataset(name, dataset_id=None, count=None):
    out = {"name": name, "id": dataset_id, "count": count}
    try:
        key, err = first_source_key(name)
        if err:
            out["status"] = err
            return out
        r = S.get(f"{S3}/usgs-lidar-public/{key}", timeout=TIMEOUT)
        if r.status_code != 200:
            out["status"] = f"get {r.status_code}"
            return out
        meta = r.json()
        wkts = collect_wkts(meta)
        classes = sorted({classify(w) for w in wkts}) or ["NO_WKT"]
        out["status"] = "ok"
        out["n_entries"] = len(wkts)
        out["vertical_classes"] = classes
        out["vertical_class"] = classes[0] if len(classes) == 1 else "MIXED:" + ",".join(classes)
        out["wkt"] = wkts[0] if wkts else ""
        compd = COMPD.search(out["wkt"])
        out["compound_name"] = compd.group(1) if compd else ""
        v = VERT_CS.search(out["wkt"])
        out["vertical_name"] = v.group(1) if v else ""
        m = VERT_DATUM.search(out["wkt"])
        out["vert_datum"] = m.group(1) if m else ""
        out["vert_datum_code"] = m.group(2) if m else ""
        out["vert_datum_epsg"] = m.group(3) if m else ""
    except (requests.exceptions.RequestException, json.JSONDecodeError) as exc:
        # External-service and malformed-metadata problems become an error row
        # so one bad dataset doesn't abort the survey. MemoryError and
        # programming errors propagate instead of posing as an assumed datum.
        out["status"] = "error"
        out["error"] = repr(exc)[:200]
    return out


def survey(feature):
    props = feature["properties"]
    return survey_dataset(
        props["name"], props.get("id"), props.get("count"))


def survey_names(names, workers=16):
    """Survey the named datasets in parallel, preserving input order."""
    names = list(names)
    with cf.ThreadPoolExecutor(workers) as pool:
        return list(pool.map(survey_dataset, names))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--workers", type=int, default=16)
    ap.add_argument("--out", default="vcrs_survey.jsonl")
    ap.add_argument("--geojson", default="resources.geojson")
    args = ap.parse_args()

    with open(args.geojson) as f:
        feats = json.load(f)["features"]
    if args.limit:
        feats = feats[: args.limit]

    counts = {}
    with open(args.out, "w") as out, cf.ThreadPoolExecutor(args.workers) as pool:
        for i, res in enumerate(pool.map(survey, feats), 1):
            out.write(json.dumps(res) + "\n")
            out.flush()
            key = res.get("vertical_class", res.get("status", "?"))
            counts[key] = counts.get(key, 0) + 1
            if i % 100 == 0:
                print(f"... {i}/{len(feats)}", file=sys.stderr)

    print(json.dumps(counts, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
