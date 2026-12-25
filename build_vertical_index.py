"""Build vertical_index.json from a vertical-CRS survey of the 3DEP EPT datasets.

For every 3DEP dataset we need to know the vertical datum, because the EPT
point cloud only declares its *horizontal* CRS (Web Mercator) and leaves the
vertical component implicit. Without this the tile generator cannot tell a
dataset measured from the ellipsoid (or from a local tidal datum) from one
measured from NAVD88, and heights from different datums end up mixed inside a
tile.

The stored values are always metres: the USGS EPT is served with Z in metres
even when the original LAS was in feet. Verified against the USGS Elevation
Point Query Service (EPQS) for datasets whose LAS declares US survey feet and
international feet -- the raw EPT Z matched EPQS metres, not feet. So the
``src_epsg`` recorded here is the *metre* vertical CRS of the datum; a dataset
whose source LAS is in feet still maps to the metre code (see FAMILY_EPSG).
The original unit is kept in the ``unit`` field only as provenance.

The input is the JSON-lines file produced by ``survey_vertical_crs.py`` (one
row per dataset, holding the raw ``comp_spatialreference`` WKT read from
``ept-sources``). This script re-reads that WKT, classifies the vertical datum
and unit, maps it to an EPSG vertical CRS, and writes the compact index the
tile generator loads at runtime.

Regenerating from a clean checkout (the survey reads the published 3DEP
dataset boundaries and each dataset's ept-sources metadata):

    curl -L -o resources.geojson \\
        https://raw.githubusercontent.com/hobuinc/usgs-lidar/master/boundaries/resources.geojson
    python survey_vertical_crs.py --geojson resources.geojson --out vcrs_survey.jsonl
    python build_vertical_index.py vcrs_survey.jsonl --out vertical_index.json

Why survey the EPT metadata instead of using the USGS Web Enabled Spatial
Metadata (WESM) index or NOAA's U.S. Interagency Elevation Inventory (USIEI)?
Those files describe projects, not the vertical CRS of each published EPT/LAZ
file; a comparison found hundreds of datasets unmatched and examples where the
WESM datum contradicts the EPT metadata (for example NV_LASVEGASVALLEY_2010 is
listed as EPSG:6360 while its EPT/LAZ data is ellipsoidal). See README
"Vertical Datums" and the WESM service:
https://www.usgs.gov/3d-elevation-program/3dep-spatial-metadata

The output index is written atomically: a temporary file in the destination
directory is closed successfully and then replaces the old catalog, so a failed
write never truncates the previous catalog. Rebuilding from a partial survey
keeps existing records for datasets the survey did not include.

Usage:
    python build_vertical_index.py vcrs_survey.jsonl [--out vertical_index.json]
"""
import argparse
import datetime
import json
import os
import re
import sys
import tempfile

# A vertical unit lives inside VERT_CS[...] and is written as UNIT["...", v].
# Matching ANGLEUNIT too is harmless because we only look *after* VERT_CS,
# where the only unit present is the vertical axis unit.
UNIT_RE = re.compile(r'(?:ANGLEUNIT|UNIT)\[\s*"[^"]*"\s*,\s*([0-9.eE+\-]+)')
US_FOOT = 0.3048006096012192
INTL_FOOT = 0.3048

# Metre vertical CRS EPSG code per datum family (verified against proj.db).
# Keyed by datum family alone, not by the provenance unit: 3DEP EPT point
# clouds store Z in metres regardless of the source LAS unit (verified against
# USGS EPQS), so the datum determines the transformation and the foot variants
# of a datum still map to the metre EPSG code -- the reader sees metres, not
# feet. The foot codes (6360 = NAVD88 ftUS, 8228 = NAVD88 intl ft,
# 5702 = NGVD29 ftUS) must not be used here or each height would be shrunk by
# 0.3048. The original unit is kept in the ``unit`` field only as provenance.
FAMILY_EPSG = {
    'navd88': 5703,
    'ngvd29': 7968,
    'prvd02': 6641,
    'vivd09': 6642,
    'nmvd03': 6640,
    'guvd04': 6644,
    'asvd02': 6643,
    'egm2008': 3855,
}
KNOWN_FAMILIES = frozenset(family.upper() for family in FAMILY_EPSG)
# Survey classes that mean the metadata lacked a usable vertical definition,
# not that the dataset contains a distinct vertical datum.
MISSING_DATUM_CLASSES = frozenset({'NO_WKT', 'NO_VERTICAL'})

# Territories have no NAVD88. Converting their heights to NAVD88 would be a
# ballpark guess, so we keep the local tidal datum as the target instead.
TERRITORY_TARGET = {
    'prvd02': 6641,
    'vivd09': 6642,
    'nmvd03': 6640,
    'guvd04': 6644,
    'asvd02': 6643,
}
# Ellipsoidal datasets carry no datum of their own, so the target must come
# from where the data is. Match on the normalised dataset name because the
# survey records name the territory, not an EPSG code.
TERRITORY_NAME_TARGET = [
    ('picnmi', 6640),       # CNMI -> NMVD03
    ('guam', 6644),         # Guam -> GUVD04
    ('americansamoa', 6643),  # American Samoa -> ASVD02
    ('virginislands', 6642),  # US Virgin Islands -> VIVD09
    ('puertorico', 6641),   # Puerto Rico -> PRVD02
]
DEFAULT_TARGET = 5703  # NAVD88 metres, for CONUS and Alaska

# The survey preserves the VERT_DATUM AUTHORITY EPSG code when the WKT has one.
# That code names the datum even when the datum's text labels are unrecognised,
# so consult it before falling back to matching names.
AUTHORITY_FAMILY = {
    '5030': 'ELLIPSOIDAL',
    '5103': 'NAVD88',
    '5102': 'NGVD29',
    '1123': 'PRVD02',
    '1124': 'VIVD09',
    '1125': 'ASVD02',
    '1126': 'GUVD04',
    '1119': 'NMVD03',
    '1027': 'EGM2008',
}

# Order matters: check the more specific/authoritative families first.
FAMILY_TOKENS = [
    ('egm2008', 'EGM2008'),
    ('localmeansealevel', 'LMSL'),
    ('ellipsoid', 'ELLIPSOIDAL'),
    ('northamericanverticaldatum1988', 'NAVD88'),
    ('navd1988', 'NAVD88'),
    ('navd88', 'NAVD88'),
    ('nationalgeodeticverticaldatum1929', 'NGVD29'),
    ('ngvd29', 'NGVD29'),
    ('prvd02', 'PRVD02'),
    ('puertoricoverticaldatum', 'PRVD02'),
    ('vivd09', 'VIVD09'),
    ('vivd', 'VIVD09'),
    ('virginislands', 'VIVD09'),
    ('virginislandsverticaldatum', 'VIVD09'),
    ('guvd04', 'GUVD04'),
    ('guvd', 'GUVD04'),
    ('guam', 'GUVD04'),
    ('guamverticaldatum', 'GUVD04'),
    ('asvd02', 'ASVD02'),
    ('asvd', 'ASVD02'),
    ('americansamoa', 'ASVD02'),
    ('samoaverticaldatum', 'ASVD02'),
    ('nmvd03', 'NMVD03'),
    ('nmvd', 'NMVD03'),
    ('northernmarianas', 'NMVD03'),
    ('northernmarianasverticaldatum', 'NMVD03'),
]


def norm(text):
    """Lowercase and drop separators, so 'NAVD_1988' becomes 'navd1988'."""
    return re.sub(r'[^a-z0-9]', '', (text or '').lower())


def vertical_unit(wkt):
    """Return 'm', 'ftUS', 'ft', or None for the vertical axis unit."""
    i = (wkt or '').find('VERT_CS')
    if i < 0:
        return None
    m = UNIT_RE.search(wkt[i:])
    if not m:
        return None
    v = float(m.group(1))
    if abs(v - 1.0) < 1e-9:
        return 'm'
    if abs(v - INTL_FOOT) < 1e-9:
        return 'ft'
    if abs(v - US_FOOT) < 1e-6:
        return 'ftUS'
    return None


def datum_family_from_values(authority, *names):
    """Infer the datum family from a VERT_DATUM authority and text labels."""
    authority = str(authority or '').strip()
    if authority in AUTHORITY_FAMILY:
        return AUTHORITY_FAMILY[authority]
    blob = ' '.join(norm(name) for name in names)
    for token, family in FAMILY_TOKENS:
        if token in blob:
            return family
    return None


def datum_family(row):
    """Infer the datum family from the declared authority or name fields."""
    return datum_family_from_values(
        row.get('vert_datum_epsg'),
        row.get('vertical_name'),
        row.get('vert_datum'))


def classify(row):
    """Return an index record for one survey row."""
    wkt = row.get('wkt') or ''
    unit = vertical_unit(wkt)
    family = datum_family(row)

    # Datasets flagged MIXED by the survey carry more than one vertical CRS
    # across their LAZ files. The stored WKT is only one representative, so we
    # cannot split them; fall back to the representative and mark it. Repeated
    # records for the same datum are not mixed.
    classes = row.get('vertical_classes') or []
    mixed = len(set(classes) - MISSING_DATUM_CLASSES) > 1

    status = row.get('status')
    if status != 'ok':
        return {
            'kind': 'unknown',
            'unit': unit,
            'src_epsg': FAMILY_EPSG['navd88'],
            'assume': True,
            'mixed': mixed,
            'note': f'survey status: {status}',
        }

    if family == 'ELLIPSOIDAL':
        # Heights are ellipsoidal; the datum must be applied with a geoid
        # model, so no single vertical EPSG describes the source.
        return {
            'kind': 'ellipsoidal',
            'unit': unit or 'm',
            'src_epsg': None,
            'assume': False,
            'mixed': mixed,
            'note': 'ellipsoidal heights; needs a geoid model',
        }

    if family in KNOWN_FAMILIES:
        epsg = FAMILY_EPSG.get(family.lower())
        if epsg is not None:
            return {
                'kind': family.lower(),
                'unit': unit,
                'src_epsg': epsg,
                'assume': False,
                'mixed': mixed,
                'note': '' if not mixed else 'mixed vertical datums within dataset',
            }

    # Unknown or missing datum. Assume NAVD88 (the 3DEP default) using the
    # unit we could still read, and flag it so the pipeline logs loudly.
    assumed = FAMILY_EPSG['navd88'] if unit else None
    note = 'datum unknown'
    if family == 'LMSL':
        note = 'local mean sea level; treated as NAVD88'
    elif family:
        note = f'datum {family} without a known unit; treated as NAVD88'
    if unit is None:
        note += '; no vertical unit found, assuming metres'
    return {
        'kind': 'unknown',
        'unit': unit,
        'src_epsg': assumed or 5703,
        'assume': True,
        'mixed': mixed,
        'note': note,
    }


def target_epsg(name, record):
    if record['kind'] in TERRITORY_TARGET:
        return TERRITORY_TARGET[record['kind']]
    if record['kind'] == 'ellipsoidal':
        blob = norm(name)
        for token, epsg in TERRITORY_NAME_TARGET:
            if token in blob:
                return epsg
    return DEFAULT_TARGET


def validate_index(index):
    """Validate the catalog schema and return its ``datasets`` mapping.

    Lambda adoption and the standalone builder both use this check, so a
    malformed preservation baseline is rejected before rebuild code tries to
    read fields such as ``kind`` from its records.
    """
    if not isinstance(index, dict):
        raise ValueError(
            f"vertical index must be an object, not {type(index).__name__}")
    datasets = index.get('datasets')
    if not isinstance(datasets, dict):
        raise ValueError(
            f"'datasets' must be an object, not {type(datasets).__name__}")
    for name, record in datasets.items():
        if not isinstance(record, dict):
            raise ValueError(f"dataset {name!r} is not an object")
        missing = {'kind', 'unit', 'src_epsg', 'assume', 'mixed', 'note',
                   'target_epsg'} - record.keys()
        if missing:
            raise ValueError(
                f"dataset {name!r} is missing fields: {sorted(missing)}")
        if not isinstance(record['kind'], str) or not record['kind']:
            raise ValueError(f"dataset {name!r} has an invalid 'kind'")
        if record['unit'] is not None and not isinstance(record['unit'], str):
            raise ValueError(f"dataset {name!r} has an invalid 'unit'")
        src_epsg = record['src_epsg']
        if src_epsg is not None and (
                not isinstance(src_epsg, int) or isinstance(src_epsg, bool)):
            raise ValueError(f"dataset {name!r} has an invalid 'src_epsg': "
                             f"{src_epsg!r}")
        if src_epsg is None and record['kind'] != 'ellipsoidal':
            raise ValueError(
                f"dataset {name!r} has no source EPSG and is not ellipsoidal")
        if not isinstance(record['assume'], bool):
            raise ValueError(f"dataset {name!r} has an invalid 'assume'")
        if not isinstance(record['mixed'], bool):
            raise ValueError(f"dataset {name!r} has an invalid 'mixed'")
        if not isinstance(record['note'], str):
            raise ValueError(f"dataset {name!r} has an invalid 'note'")
        target_epsg = record['target_epsg']
        if not isinstance(target_epsg, int) or isinstance(target_epsg, bool):
            raise ValueError(
                f"dataset {name!r} has a non-integer 'target_epsg': "
                f"{target_epsg!r}")
    return datasets


def load_existing_index(path):
    """Return the datasets from an existing index, or {} if there is none.

    A corrupt or unreadable existing index is fatal instead of being silently
    replaced, because replacing it would drop every known vertical datum.
    """
    try:
        with open(path) as f:
            index = json.load(f)
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        raise SystemExit(f'could not read existing index {path}: {e}')
    if (not isinstance(index, dict)
            or not isinstance(index.get('datasets'), dict)):
        raise SystemExit(
            f'existing index {path} has no "datasets" object')
    try:
        return validate_index(index)
    except ValueError as e:
        raise SystemExit(f'existing index {path} is invalid: {e}')


def build_index(rows, existing=None):
    """Build a vertical index from in-memory survey rows.

    Returns ``(index, counts, preserved)``; ``preserved`` lists the names of
    datasets whose known datum was kept instead of being overwritten by a
    failed or unknown survey result, plus existing datasets omitted from a
    partial survey. ``existing`` is an optional mapping of previously indexed
    datasets, used to preserve established entries.
    """
    existing = existing or {}
    if existing:
        # Preservation reads fields such as ``kind`` before writing; reject a
        # malformed baseline up front with the offending dataset name.
        validate_index({'datasets': existing})
    datasets = {}
    preserved = []
    surveyed = set()
    for row in rows:
        surveyed.add(row['name'])
        rec = classify(row)
        previous = datasets.get(row['name'], existing.get(row['name']))
        if rec.get('assume') and previous and not previous.get('assume'):
            # A failed or unknown survey lookup should not erase a datum
            # that was already established on an earlier run or by an earlier
            # row for the same dataset in this survey. Record the current
            # survey's mixed-datum evidence (or keep the old flag for a failed
            # row that carried no class evidence), and report the incoming
            # row's assumption note rather than the replaced record.
            incoming_note = rec.get('note')
            classes = set(row.get('vertical_classes') or [])
            if (row.get('status') == 'ok'
                    and classes - MISSING_DATUM_CLASSES):
                new_mixed = rec.get('mixed', False)
            else:
                new_mixed = rec.get('mixed', False) or previous.get('mixed', False)
            rec = dict(previous)
            rec['mixed'] = new_mixed
            rec['target_epsg'] = target_epsg(row['name'], rec)
            preserved.append((row['name'], incoming_note))
        else:
            rec['target_epsg'] = target_epsg(row['name'], rec)
        datasets[row['name']] = rec

    # A limited or interrupted survey must not drop established mappings for
    # datasets it did not cover. Copy those records forward unchanged.
    for name, previous in existing.items():
        if name in surveyed:
            continue
        rec = dict(previous)
        rec['target_epsg'] = target_epsg(name, rec)
        datasets[name] = rec
        preserved.append((name, 'omitted from survey'))

    counts = {}
    for rec in datasets.values():
        key = (rec['kind'], rec['unit'], rec['assume'])
        counts[key] = counts.get(key, 0) + 1

    index = {
        '_meta': {
            'description': (
                'Vertical datum and unit for every 3DEP dataset. Generated by '
                'build_vertical_index.py; do not edit by hand. Unknown entries '
                'are assumed NAVD88 and flagged with assume=true.'
            ),
            'generated': datetime.date.today().isoformat(),
            'n_datasets': len(datasets),
        },
        'datasets': datasets,
    }
    return index, counts, preserved


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('survey', help='JSON-lines survey from survey_vertical_crs.py')
    ap.add_argument('--out', default='vertical_index.json')
    args = ap.parse_args()

    with open(args.survey) as f:
        rows = [json.loads(line) for line in f if line.strip()]
    index, counts, preserved = build_index(
        rows, existing=load_existing_index(args.out))
    for name, note in preserved:
        if note == 'omitted from survey':
            print(
                f"preserved existing vertical datum for {name} "
                "(omitted from survey)",
                file=sys.stderr)
        else:
            print(
                f"preserved known vertical datum for {name} "
                f"(survey now reports assumption: {note!r})",
                file=sys.stderr)
    directory = os.path.dirname(os.path.abspath(args.out)) or '.'
    tmp = tempfile.NamedTemporaryFile(
        'w', dir=directory, prefix='.' + os.path.basename(args.out) + '.',
        suffix='.tmp', delete=False)
    tmp_path = tmp.name
    try:
        with tmp:
            json.dump(index, tmp, indent=1, sort_keys=True)
            tmp.write('\n')
            tmp.flush()
            os.fsync(tmp.fileno())
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, args.out)
    except BaseException:
        try:
            os.remove(tmp_path)
        except FileNotFoundError:
            pass
        raise

    print(f'wrote {len(index["datasets"])} datasets to {args.out}',
          file=sys.stderr)
    if preserved:
        print(
            f'preserved {len(preserved)} known record(s) whose survey lookup '
            'failed, was unknown, or was omitted',
            file=sys.stderr)
    for (kind, unit, assume), n in sorted(counts.items(), key=lambda kv: -kv[1]):
        flag = ' (assumed)' if assume else ''
        print(f'{n:5d}  {kind:12s} {str(unit):5s}{flag}', file=sys.stderr)


if __name__ == '__main__':
    main()
