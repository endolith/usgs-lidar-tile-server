"""Download the PROJ grid files needed to convert 3DEP heights to one datum.

The 3DEP point clouds store heights in several vertical datums and units
(NAVD88 metres, NAVD88 US survey feet, local tidal datums, and the ellipsoid).
Converting them to a single datum is not pure arithmetic: PROJ needs geoid,
EGM2008 and VERTCON grid models to translate between the zero points. Without
the grids PROJ silently leaves Z untouched, which is what caused the seams and
spikes reported in issue #63.

This script fetches the grid files from https://cdn.proj.org into a PROJ data
directory. It is run while building the Docker image (see Dockerfile) and can
also be run locally to prepare a test environment. The target directory must
also contain PROJ's ``proj.db``; normally that is the environment's existing
``share/proj`` directory (find it with ``pyproj.datadir.get_data_dir()``), not
a new grid-only directory:

    python download_proj_grids.py --proj-dir "$(python -c 'import os, pyproj; print(next(p for p in pyproj.datadir.get_data_dir().split(os.pathsep) if os.path.isfile(os.path.join(p, "proj.db"))))')"

The expected byte size and SHA-256 digest of each grid are checked after
download so a truncated or corrupted file fails the build instead of producing
wrong heights later.
"""
import argparse
import hashlib
import os
import sys
import urllib.error
import urllib.request

PROJ_CDN = 'https://cdn.proj.org'

# Grid basename -> (expected size in bytes, expected SHA-256 digest), verified
# against https://cdn.proj.org. The size rejects truncation cheaply; the digest
# catches corrupt or substituted files.
PROJ_GRIDS = {
    # Geoid models: convert ellipsoidal heights to NAVD88.
    'us_noaa_g2018u0.tif': (
        16_742_155,
        'fa9a407ac7ee3f5a3694008e4bcd09ce9cc250452f0c3b11700a4960340abce2',
    ),  # CONUS (GEOID18)
    'us_noaa_g2012ba0.tif': (
        11_342_483,
        '3b854ebf5aac8442426665a033bea918249c570cd355d99b812e3ec59b4b9e41',
    ),  # Alaska (GEOID12B)
    # Guam/Commonwealth of the Northern Mariana Islands: geoid plus the
    # NADCON5 horizontal steps PROJ chains when converting to NMVD03 (6640).
    'us_noaa_g2009g01.tif': (
        159_961,
        '8f998bacda5ae1d63064cddb6da633ef8187aaa14fb54555cd8889f6c993d38e',
    ),
    'us_noaa_g2012bg0.tif': (
        159_856,
        'a4a80f1762b18418f32f44cf27ee911403e9d67def6e1948de74f0f5e8958e1a',
    ),
    'us_noaa_guhpgn.tif': (
        3_396,
        '60247e948b1b2b3c2b49a08a4538023eae3e1f3764a937e8d99247556f268f4e',
    ),
    'us_noaa_nadcon5_gu63_nad83_1993_guamcnmi.tif': (
        16_246,
        'b52ce61a85307ae2efe8229df27fe6169c74bec2da82973e47117f2d06e50291',
    ),
    'us_noaa_nadcon5_nad83_1993_nad83_2002_guamcnmi.tif': (
        7_143,
        '721259f197e50304051c4511b0aaddb846aaabcc7cf29399a08cb8204bc90ccd',
    ),
    'us_noaa_nadcon5_nad83_2002_nad83_ma11_guamcnmi.tif': (
        96_703,
        '657363b09b5b77a580a45a66a32dbd121476c70afe5b16d7989becd43770f4d6',
    ),
    # American Samoa (ASVD02): geoid models PROJ selects for ellipsoidal
    # heights -> ASVD02 (6643).
    'us_noaa_g2012bs0.tif': (
        286_060,
        'df47cd60d5d658b02c594159c9c70eaa5eaf99f62716547d49dd79dd31c9c43e',
    ),
    'us_noaa_g2009s01.tif': (
        286_662,
        '94aed68e731cd450a02431afe2b4fe40587b25984af4ec992f5fb981d8fb7790',
    ),
    # Global EGM2008 geoid: the one EGM2008 dataset, and EGM2008 <-> NAVD88.
    'us_nga_egm08_25.tif': (
        80_585_622,
        '4191d471eefebf24091b56dbc604353cb3b8cf8cc70e448bb9ae56a272bef17a',
    ),
    # VERTCON: NGVD29 (US survey feet) -> NAVD88, split east/central/west.
    'us_noaa_vertconc.tif': (
        696_227,
        '2e56823c84d9e191e3c5157da37e31ce6489e9e750f162524173ba3a940916c9',
    ),
    'us_noaa_vertcone.tif': (
        561_137,
        '867f1a943bce71a8c8ed5b43cce0c3590d49f94c1054793497e083cc53f3d3b0',
    ),
    'us_noaa_vertconw.tif': (
        618_516,
        'c9f314340de964cbe21f499b20615475ef3f73a2a02bab3a3f80a6d21af55522',
    ),
    # Additional geoid candidates PROJ selects for some of the transformations
    # above; their absence would make PROJ fall back to a ballpark shift.
    'us_noaa_g2018p0.tif': (
        218_771,
        'a654a89cfc0d220620cad4e41fc076f9b4ed6e46edbf2ce373f6a0e75746cee8',
    ),
    'us_noaa_g2009p01.tif': (
        225_100,
        'f55ba5c66b1c425175fc59d9421f773171276736438df13d74152bffd422f7bd',
    ),
}


class GridDownloadError(RuntimeError):
    """A grid could not be fetched from the CDN or failed its integrity check."""


def missing_grids(proj_dir):
    """Return the grid basenames in PROJ_GRIDS that are absent from proj_dir."""
    return [name for name in PROJ_GRIDS
            if not os.path.exists(os.path.join(proj_dir, name))]


def _copy_response(response, out, url):
    """Stream response body, treating only network read failures as download errors."""
    while True:
        try:
            chunk = response.read(1024 * 1024)
        except (urllib.error.URLError, TimeoutError) as e:
            raise GridDownloadError(f'{url}: {e}') from e
        if not chunk:
            return
        out.write(chunk)


def _sha256(path):
    digest = hashlib.sha256()
    with open(path, 'rb') as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def _is_intact(path, expected_size, expected_sha256):
    return (os.path.exists(path)
            and os.path.getsize(path) == expected_size
            and _sha256(path) == expected_sha256)


def download_grid(name, expected_size, expected_sha256, proj_dir):
    """Download one grid unless an intact copy already exists."""
    dest = os.path.join(proj_dir, name)
    if _is_intact(dest, expected_size, expected_sha256):
        return 'cached'

    tmp = dest + '.part'
    url = f'{PROJ_CDN}/{name}'
    print(f'downloading {url}', file=sys.stderr)
    # urlretrieve() has no timeout and can hang the build on a stalled
    # connection; urlopen() streams with an explicit timeout instead. Keep the
    # timeout handling scoped to network reads so a filesystem timeout (for
    # example from a network-mounted --proj-dir) is not misreported as a CDN
    # problem.
    try:
        response = urllib.request.urlopen(url, timeout=60)
    except (urllib.error.URLError, TimeoutError) as e:
        raise GridDownloadError(f'{url}: {e}') from e
    try:
        with response, open(tmp, 'wb') as out:
            _copy_response(response, out, url)

        got = os.path.getsize(tmp)
        if got != expected_size:
            raise GridDownloadError(
                f'{name}: expected {expected_size} bytes but got {got}. '
                'The download was truncated or the file changed on the CDN.')

        got_sha256 = _sha256(tmp)
        if got_sha256 != expected_sha256:
            raise GridDownloadError(
                f'{name}: expected SHA-256 {expected_sha256} but got '
                f'{got_sha256}. The file is corrupt or changed on the CDN.')

        os.replace(tmp, dest)
    except BaseException:
        if os.path.exists(tmp):
            os.remove(tmp)
        raise
    return 'downloaded'


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--proj-dir', required=True,
                        help='PROJ data directory (containing proj.db) to '
                             'download the grids into')
    args = parser.parse_args()

    proj_db = os.path.join(args.proj_dir, 'proj.db')
    if not os.path.isfile(proj_db):
        print(
            f'error: {args.proj_dir} does not contain proj.db; pass the PROJ '
            'data directory (for example the value of '
            'pyproj.datadir.get_data_dir())',
            file=sys.stderr)
        return 1

    counts = {'cached': 0, 'downloaded': 0}
    try:
        for name, (size, sha256) in PROJ_GRIDS.items():
            counts[download_grid(name, size, sha256, args.proj_dir)] += 1
    except GridDownloadError as e:
        # Network and truncated-CDN failures get a one-line message; system
        # errors such as a failed write keep their traceback so they are not
        # mistaken for a download problem.
        print(f'error: {e}', file=sys.stderr)
        return 1

    total = sum(size for size, _ in PROJ_GRIDS.values())
    print(
        f'{len(PROJ_GRIDS)} PROJ grids in {args.proj_dir} '
        f'({counts["downloaded"]} downloaded, {counts["cached"]} cached, '
        f'{total / 1e6:.1f} MB total)',
        file=sys.stderr)
    return 0


if __name__ == '__main__':
    sys.exit(main())
