"""Survey the vertical CRS of every 3DEP EPT dataset.

For each dataset in resources.geojson, list and read every
ept-sources/*.json metadata chunk (following S3 listing pagination) and collect
metadata["readers.las"]["comp_spatialreference"] across all chunks. That WKT is
the only place the source vertical datum survives; ept.json itself only carries
srs.horizontal.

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
import html
import json
import re
import sys
import time
import urllib.parse

import requests

from build_vertical_index import KNOWN_FAMILIES, datum_family_from_values

BASE = "https://s3-us-west-2.amazonaws.com/usgs-lidar-public"
S3 = "https://s3-us-west-2.amazonaws.com"
LIST = S3 + "/usgs-lidar-public?list-type=2&prefix={prefix}&max-keys=1000"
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


def _request_timeout(timeout, deadline):
    """Return a request timeout under the overall survey deadline, or None."""
    if deadline is None:
        return timeout
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        return None
    return min(timeout, remaining)


def source_metadata_keys(name, timeout=TIMEOUT, deadline=None):
    """List every metadata chunk for a dataset, following S3 pagination."""
    prefix = f"{name}/ept-sources/"
    keys = []
    token = None
    while True:
        request_timeout = _request_timeout(timeout, deadline)
        if request_timeout is None:
            return None, "timeout"
        url = LIST.format(prefix=prefix)
        if token is not None:
            url += "&continuation-token=" + urllib.parse.quote(token, safe="")
        r = S.get(url, timeout=request_timeout)
        if r.status_code != 200:
            return None, f"list {r.status_code}"
        keys.extend(re.findall(r"<Key>([^<]+)</Key>", r.text))
        match = re.search(
            r"<NextContinuationToken>([^<]+)</NextContinuationToken>", r.text)
        if match is None:
            break
        token = html.unescape(match.group(1))
    chunks = []
    for key in keys:
        relative = key[len(prefix):] if key.startswith(prefix) else key
        if re.fullmatch(r"\d+\.json", relative):
            chunks.append(key)
    if not chunks:
        return None, "no json"
    chunks.sort(key=lambda key: int(key.rsplit("/", 1)[-1].removesuffix(".json")))
    return chunks, None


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
    identity = norm(dname)
    if not identity or identity == "unknown":
        identity = norm(vname)
        if identity == "unknown":
            identity = ""
    family = datum_family_from_values(dauth, vname, dname)
    if family in KNOWN_FAMILIES or family == "ELLIPSOIDAL":
        return family
    if dauth:
        authority = norm(dauth)
        identity = f"{identity}:epsg{authority}" if identity else f"epsg{authority}"
    return f"OTHER:{identity}" if identity else "OTHER"


def survey_dataset(name, dataset_id=None, count=None, timeout=TIMEOUT,
                   deadline=None):
    out = {"name": name, "id": dataset_id, "count": count}
    try:
        keys, err = source_metadata_keys(
            name, timeout=timeout, deadline=deadline)
        if err == "timeout":
            out["status"] = "timeout"
            out["error"] = "vertical CRS survey deadline exceeded"
            return out
        if err:
            out["status"] = err
            return out
        wkts = []
        for key in keys:
            request_timeout = _request_timeout(timeout, deadline)
            if request_timeout is None:
                out["status"] = "timeout"
                out["error"] = "vertical CRS survey deadline exceeded"
                return out
            r = S.get(f"{S3}/usgs-lidar-public/{key}",
                      timeout=request_timeout)
            if r.status_code != 200:
                out["status"] = f"get {r.status_code}"
                return out
            wkts.extend(collect_wkts(r.json()))
        classes = sorted({classify(w) for w in wkts}) or ["NO_WKT"]
        out["status"] = "ok"
        out["n_entries"] = len(wkts)
        out["vertical_classes"] = classes
        out["vertical_class"] = classes[0] if len(classes) == 1 else "MIXED:" + ",".join(classes)
        def representative_rank(wkt):
            vertical_class = classify(wkt)
            if vertical_class in KNOWN_FAMILIES or vertical_class == "ELLIPSOIDAL":
                return 0
            if vertical_class not in ("NO_WKT", "NO_VERTICAL"):
                return 1
            return 2

        representative = min(wkts, key=representative_rank, default="")
        out["wkt"] = representative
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


def survey_names(names, workers=16, timeout=None):
    """Survey the named datasets in parallel, preserving input order.

    When timeout is given it bounds the whole survey, not just one request.
    Each worker's HTTP timeout is capped to the remaining budget, and any row
    unfinished at the deadline becomes a failed timeout row so the caller's
    known-baseline fallback can still run.
    """
    names = list(names)
    if timeout is None:
        with cf.ThreadPoolExecutor(workers) as pool:
            return list(pool.map(survey_dataset, names))
    timeout = float(timeout)
    deadline = time.monotonic() + max(0.0, timeout)

    def bounded_survey(name):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return {
                "name": name,
                "status": "timeout",
                "error": "vertical CRS survey deadline exceeded",
            }
        return survey_dataset(
            name, timeout=min(TIMEOUT, remaining), deadline=deadline)

    rows = [None] * len(names)
    pool = cf.ThreadPoolExecutor(workers)
    futures = {
        pool.submit(bounded_survey, name): (i, name)
        for i, name in enumerate(names)
    }
    try:
        done, pending = cf.wait(futures, timeout=max(0.0, timeout))
        for future in done:
            i, _ = futures[future]
            rows[i] = future.result()
        for future in pending:
            future.cancel()
            i, name = futures[future]
            rows[i] = {
                "name": name,
                "status": "timeout",
                "error": (
                    f"vertical CRS survey exceeded {timeout:g}s deadline"),
            }
        return rows
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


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
