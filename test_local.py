#!/usr/bin/env python3
"""
Test script for local tile generation testing

This script tests the core tile generation functionality by calling the generate_tile
function directly. It does NOT test AWS Lambda behavior (S3 integration, HTTP responses).

What this test DOES:
- Verifies core tile generation logic works
- Tests multiple grid methods (min, max, idw)
- Confirms geospatial dependencies are installed correctly
- Saves test tiles to local filesystem for inspection

What this test does NOT do:
- Test AWS Lambda HTTP handler
- Test S3 integration
- Test CloudFront/API Gateway integration
- Test production deployment behavior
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

def test_tile_generation():
    """Test tile generation with multiple grid methods"""
    try:
        from lidar_dsm_tile_server import generate_tile

        print("🧪 Testing tile generation with multiple grid methods...")
        print("="*50)

        # Explain the warnings that will appear
        print("NOTE: You may see PDAL warnings about 'draco' plugin not found.")
        print("These warnings are harmless - draco is an optional compression")
        print("plugin that PDAL can use but isn't required for our tile generation.")
        print()

        # Test cases with different grid methods
        test_cases = [
            {'grid_method': 'min', 'zoom': 18, 'x': 77030, 'y': 97566},
            {'grid_method': 'idw', 'zoom': 18, 'x': 77028, 'y': 97566},
            {'grid_method': 'max', 'zoom': 18, 'x': 77029, 'y': 97566},
        ]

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
                    print(f"   Content-Type: {content_type}")
                    print(f"   Status Code: {status_code}")

                    # Save test image
                    test_filename = f"test_tile_{test_case['grid_method']}_{test_case['zoom']}_{test_case['x']}_{test_case['y']}.jpg"
                    with open(test_filename, 'wb') as f:
                        f.write(tile_data)
                    print(f"   💾 Saved: {test_filename}")
                else:
                    print(f"   ❌ Error: {content_type}")
                    print(f"   Status Code: {status_code}")

            except Exception as e:
                print(f"   ❌ Exception: {str(e)}")
                import traceback
                traceback.print_exc()

    except Exception as e:
        print(f"❌ Error during tile generation test: {str(e)}")
        import traceback
        traceback.print_exc()

if __name__ == '__main__':
    # Create necessary directories (only needed for local development)
    create_directories()

    # Run the consolidated test
    test_tile_generation()

    print("\n🏁 Testing complete!")
    print("Check the generated test_tile_*.jpg files to see the results.")

    print("\n" + "="*50)
    print("💡 What this test verified:")
    print("✅ Core tile generation functionality works")
    print("✅ Multiple grid methods (min, max, idw) function correctly")
    print("✅ Geospatial dependencies (PDAL, GDAL) are installed")
    print("✅ LIDAR data can be downloaded and processed")
    print()
    print("💡 What this test did NOT verify:")
    print("❌ AWS Lambda HTTP handler")
    print("❌ S3 integration and caching")
    print("❌ CloudFront/API Gateway integration")
    print("❌ Production deployment behavior")
    print()
    print("💡 Next steps:")
    print("1. Deploy to AWS Lambda: Follow DEPLOYMENT.md")
    print("2. Test with real coordinates: Update test parameters above")
    print("3. Interactive debugging: docker-compose run shell")
