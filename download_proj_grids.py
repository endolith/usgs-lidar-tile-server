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

The expected byte size of each grid is checked after download so a truncated
file fails the build instead of producing wrong heights later.
"""
import argparse
import os
import sys
import urllib.error
import urllib.request

PROJ_CDN = 'https://cdn.proj.org'

# Grid basename -> expected size in bytes (verified against https://cdn.proj.org).
# Sizes double as a cheap integrity check.
PROJ_GRIDS = {
    # Geoid models: convert ellipsoidal heights to NAVD88.
    'us_noaa_g2018u0.tif': 16_742_155,   # CONUS (GEOID18)
    'us_noaa_g2012ba0.tif': 11_342_483,  # Alaska (GEOID12B)
    # Guam/Commonwealth of the Northern Mariana Islands: geoid plus the
    # NADCON5 horizontal steps PROJ chains when converting to NMVD03 (6640).
    'us_noaa_g2009g01.tif': 159_961,
    'us_noaa_g2012bg0.tif': 159_856,
    'us_noaa_guhpgn.tif': 3_396,
    'us_noaa_nadcon5_gu63_nad83_1993_guamcnmi.tif': 16_246,
    'us_noaa_nadcon5_nad83_1993_nad83_2002_guamcnmi.tif': 7_143,
    'us_noaa_nadcon5_nad83_2002_nad83_ma11_guamcnmi.tif': 96_703,
    # American Samoa (ASVD02): geoid models PROJ selects for ellipsoidal
    # heights -> ASVD02 (6643).
    'us_noaa_g2012bs0.tif': 286_060,
    'us_noaa_g2009s01.tif': 286_662,
    # Global EGM2008 geoid: the one EGM2008 dataset, and EGM2008 <-> NAVD88.
    'us_nga_egm08_25.tif': 80_585_622,
    # VERTCON: NGVD29 (US survey feet) -> NAVD88, split east/central/west.
    'us_noaa_vertconc.tif': 696_227,
    'us_noaa_vertcone.tif': 561_137,
    'us_noaa_vertconw.tif': 618_516,
    # Additional geoid candidates PROJ selects for some of the transformations
    # above; their absence would make PROJ fall back to a ballpark shift.
    'us_noaa_g2018p0.tif': 218_771,
    'us_noaa_g2009p01.tif': 225_100,
}


class GridDownloadError(RuntimeError):
    """A grid could not be fetched from the CDN or failed its size check."""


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


def download_grid(name, expected_size, proj_dir):
    """Download one grid unless an intact copy already exists."""
    dest = os.path.join(proj_dir, name)
    if os.path.exists(dest) and os.path.getsize(dest) == expected_size:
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

    os.makedirs(args.proj_dir, exist_ok=True)
    counts = {'cached': 0, 'downloaded': 0}
    try:
        for name, size in PROJ_GRIDS.items():
            counts[download_grid(name, size, args.proj_dir)] += 1
    except GridDownloadError as e:
        # Network and truncated-CDN failures get a one-line message; system
        # errors such as a failed write keep their traceback so they are not
        # mistaken for a download problem.
        print(f'error: {e}', file=sys.stderr)
        return 1

    total = sum(PROJ_GRIDS.values())
    print(
        f'{len(PROJ_GRIDS)} PROJ grids in {args.proj_dir} '
        f'({counts["downloaded"]} downloaded, {counts["cached"]} cached, '
        f'{total / 1e6:.1f} MB total)',
        file=sys.stderr)
    return 0


if __name__ == '__main__':
    sys.exit(main())
