#!/usr/bin/env python3
"""
Test script for local tile generation testing
"""

import os
import sys

# Add the current directory to Python path so we can import the main module
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

def create_directories():
    """Create necessary directories for local development"""
    print("📁 Creating directories...")
    directories = ['tiles', 'dsms', 'pointclouds']
    for dir in directories:
        if not os.path.exists(dir):
            os.makedirs(dir)
            print(f"   Created: {dir}")
    print()

def test_direct_function():
    """Test the generate_tile function directly"""
    try:
        from lidar_dsm_tile_server import generate_tile

        print("🧪 Testing direct function call...")
        print("="*50)

        # Explain the warnings that will appear
        print("NOTE: You may see PDAL warnings about 'draco' plugin not found.")
        print("These warnings are harmless - draco is an optional compression")
        print("plugin that PDAL can use but isn't required for our tile generation.")
        print()

        # Test parameters - using coordinates that we know have data
        grid_method = "min"
        zoom = 18
        x = 77030
        y = 97566

        print(f"Generating tile: {grid_method}/{zoom}/{x}/{y}")

        # Generate the tile directly
        tile_data, content_type, status_code = generate_tile(grid_method, zoom, x, y)

        if tile_data is not None:
            print(f"✅ Success! Generated tile with {len(tile_data)} bytes")
            print(f"   Content-Type: {content_type}")
            print(f"   Status Code: {status_code}")

            # Save the tile for inspection
            output_file = f"test_tile_{grid_method}_{zoom}_{x}_{y}.jpg"
            with open(output_file, 'wb') as f:
                f.write(tile_data)
            print(f"   Saved tile as: {output_file}")

        else:
            print(f"❌ Failed to generate tile: {content_type}")
            print(f"   Status Code: {status_code}")

    except Exception as e:
        print(f"❌ Error during direct function test: {str(e)}")
        import traceback
        traceback.print_exc()

def test_multiple_tiles():
    """Test multiple tile generation methods"""

    try:
        from lidar_dsm_tile_server import generate_tile

        test_cases = [
            {'grid_method': 'idw', 'zoom': 18, 'x': 77028, 'y': 97566},
            {'grid_method': 'max', 'zoom': 18, 'x': 77029, 'y': 97566},
        ]

        print("🧪 Testing multiple tile generation methods...")
        print("="*50)

        for i, test_case in enumerate(test_cases, 1):
            print(f"\n📋 Test {i}: {test_case['grid_method']}/{test_case['zoom']}/{test_case['x']}/{test_case['y']}")

            try:
                # Generate the tile directly
                tile_data, content_type, status_code = generate_tile(
                    test_case['grid_method'],
                    test_case['zoom'],
                    test_case['x'],
                    test_case['y']
                )

                if tile_data is not None:
                    print(f"   ✅ Success! Generated {len(tile_data)} bytes")

                    # Save test image
                    test_filename = f"test_tile_{test_case['grid_method']}_{test_case['zoom']}_{test_case['x']}_{test_case['y']}.jpg"
                    with open(test_filename, 'wb') as f:
                        f.write(tile_data)
                    print(f"   💾 Saved: {test_filename}")
                else:
                    print(f"   ❌ Error: {content_type}")

            except Exception as e:
                print(f"   ❌ Exception: {str(e)}")

    except Exception as e:
        print(f"❌ Error during multiple tiles test: {str(e)}")
        import traceback
        traceback.print_exc()

if __name__ == '__main__':
    # Create necessary directories
    create_directories()

    # Run tests
    test_direct_function()
    print("\n" + "="*50)
    test_multiple_tiles()

    print("\n🏁 Testing complete!")
    print("Check the generated test_tile_*.jpg files to see the results.")

    print("\n" + "="*50)
    print("💡 Next steps:")
    print("1. Deploy to AWS Lambda: Follow DEPLOYMENT.md")
    print("2. Test with real coordinates: Update test parameters above")
    print("3. Interactive debugging: docker-compose run shell")
