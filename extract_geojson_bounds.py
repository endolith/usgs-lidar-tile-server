#!/usr/bin/env python3
"""
Extract the actual bounds from resources.geojson to verify the 3DEP coverage regions.
"""

import json
import sys

def main():
    try:
        with open('resources.geojson', 'r') as f:
            data = json.load(f)

        print("3DEP Resources.geojson Analysis")
        print("=" * 50)

        # Get the overall bounds
        if 'bbox' in data:
            bbox = data['bbox']
            print(f"Overall bbox: {bbox}")
            print(f"  Longitude: {bbox[0]} to {bbox[2]}")
            print(f"  Latitude:  {bbox[1]} to {bbox[3]}")
            print()

        # Analyze individual features to find distinct regions
        if 'features' in data:
            features = data['features']
            print(f"Total features: {len(features)}")

            # Collect all coordinates to find distinct regions
            all_coords = []
            for feature in features:
                if 'geometry' in feature and 'coordinates' in feature['geometry']:
                    coords = feature['geometry']['coordinates']
                    if feature['geometry']['type'] == 'Polygon':
                        all_coords.extend(coords[0])  # First ring of polygon
                    elif feature['geometry']['type'] == 'MultiPolygon':
                        for polygon in coords:
                            all_coords.extend(polygon[0])  # First ring of each polygon

            if all_coords:
                # Find distinct longitude regions
                lons = [coord[0] for coord in all_coords]
                lats = [coord[1] for coord in all_coords]

                print(f"Longitude range: {min(lons):.6f} to {max(lons):.6f}")
                print(f"Latitude range:  {min(lats):.6f} to {max(lats):.6f}")
                print()

                # Group by longitude regions (approximate)
                lons_sorted = sorted(set(lons))
                print("Longitude distribution:")
                for i, lon in enumerate(lons_sorted):
                    if i % 100 == 0:  # Sample every 100th to avoid too much output
                        print(f"  {lon:.2f}°")

                # Look for gaps in longitude to identify distinct regions
                print("\nAnalyzing longitude gaps to identify distinct regions...")
                gaps = []
                for i in range(len(lons_sorted) - 1):
                    gap = lons_sorted[i+1] - lons_sorted[i]
                    if gap > 1.0:  # Gap larger than 1 degree
                        gaps.append((lons_sorted[i], lons_sorted[i+1], gap))

                print("Major longitude gaps (>1°):")
                for start, end, gap in gaps:
                    print(f"  {start:.2f}° to {end:.2f}° (gap: {gap:.2f}°)")

                # Try to identify distinct regions
                print("\nSuggested distinct regions:")
                if gaps:
                    regions = []
                    current_start = lons_sorted[0]
                    for start, end, gap in gaps:
                        regions.append((current_start, start))
                        current_start = end
                    regions.append((current_start, lons_sorted[-1]))

                    for i, (start, end) in enumerate(regions):
                        # Find lat bounds for this region
                        region_lons = [lon for lon in lons if start <= lon <= end]
                        region_lats = [lat for lon, lat in zip(lons, lats) if start <= lon <= end]
                        if region_lats:
                            lat_min, lat_max = min(region_lats), max(region_lats)
                            print(f"  Region {i+1}: Lon({start:.2f}° to {end:.2f}°), Lat({lat_min:.2f}° to {lat_max:.2f}°)")
                else:
                    print("  No major gaps found - single continuous region")

    except FileNotFoundError:
        print("Error: resources.geojson not found")
        sys.exit(1)
    except json.JSONDecodeError as e:
        print(f"Error parsing JSON: {e}")
        sys.exit(1)
    except Exception as e:
        print(f"Error: {e}")
        sys.exit(1)

if __name__ == "__main__":
    main()
