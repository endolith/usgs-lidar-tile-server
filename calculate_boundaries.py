#!/usr/bin/env python3
"""
Script to calculate the total boundaries from resources.geojson
"""

import geopandas as gpd
import json

def calculate_total_boundaries():
    """Calculate the total bounding box of all USGS 3DEP datasets."""
    print("Loading resources.geojson...")

    # Load with GeoPandas
    df = gpd.read_file('resources.geojson')
    print(f"Loaded {len(df)} datasets")

    # Project to EPSG:3857
    print('Projecting boundaries to EPSG:3857...')
    df_3857 = df.to_crs('EPSG:3857')

    # Calculate the total bounding box by taking the union of all geometries
    print('Calculating total bounding box...')
    total_boundaries = df_3857.unary_union

    # Get the bounds
    bounds = total_boundaries.bounds
    print(f"Total 3DEP boundaries (EPSG:3857): {bounds}")

    # Convert to a simple bounding box for easier use in the authorizer
    bbox = {
        'minx': bounds[0],
        'miny': bounds[1],
        'maxx': bounds[2],
        'maxy': bounds[3]
    }

    print(f"Bounding box: {bbox}")

    # Also calculate the bounds in WGS84 for reference
    df_wgs84 = df.to_crs('EPSG:4326')
    total_boundaries_wgs84 = df_wgs84.unary_union
    bounds_wgs84 = total_boundaries_wgs84.bounds
    print(f"Total 3DEP boundaries (WGS84): {bounds_wgs84}")

    return bbox

if __name__ == "__main__":
    bbox = calculate_total_boundaries()

    print("\n" + "="*60)
    print("COPY THIS TO THE AUTHORIZER:")
    print("="*60)
    print(f"# Total 3DEP coverage boundaries (EPSG:3857)")
    print(f"# Calculated from resources.geojson")
    print(f"THREEDEP_BOUNDS = {bbox}")
    print("="*60)
