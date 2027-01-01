FROM continuumio/miniconda3

# Copy environment file (first layer that can benefit from caching)
COPY environment.yml /tmp/environment.yml

# Create environment from file (heavy layer - should be cached)
RUN conda env create -f /tmp/environment.yml

# Make RUN commands use the new environment
SHELL ["conda", "run", "-n", "lidar", "/bin/bash", "-c"]

# Install AWS Lambda Runtime Interface Client (light layer)
RUN conda run -n lidar pip install awslambdaric

# PROJ needs geoid, EGM2008 and VERTCON grid files to actually move heights
# between vertical datums. Without them PROJ silently leaves Z unchanged, so
# we bundle the grids in the image. ~110 MB, cached unless the grid list
# changes. This layer is deliberately before the application code so a
# change to the generator or the index does not re-download the grids.
COPY download_proj_grids.py /app/download_proj_grids.py
RUN python /app/download_proj_grids.py --proj-dir /opt/conda/envs/lidar/share/proj

# Copy your code
COPY lidar_tile_generator.py /app/lidar_tile_generator.py

# Startup validation imports validate_index() from build_vertical_index.py.
# Lambda rebuilds its vertical datum index from an EPT survey when the S3
# cache is missing or over 24 hours old, so these modules must ship in the
# image. Local runs still use the bundled vertical_index.json below.
COPY survey_vertical_crs.py /app/survey_vertical_crs.py
COPY build_vertical_index.py /app/build_vertical_index.py

# The generator needs vertical_index.json (vertical datum and unit of every
# 3DEP dataset) outside Lambda to convert heights to one datum. It fails at
# startup if the file is missing, so it must be copied alongside the code.
# This bundled snapshot goes stale when 3DEP adds datasets or changes datum
# metadata; regenerate it and rebuild the image to pick up those changes.
COPY vertical_index.json /app/vertical_index.json

# --- VERSIONING -------------------------------------------------------------
# CRITICAL: ARG must be declared AFTER all cacheable layers!
#
# If ARG SERVER_VERSION is declared at the top of the Dockerfile, then every
# time the git commit hash changes (which happens on every build), Docker
# invalidates ALL layers including the heavy conda environment layer.
#
# This causes builds to take 15+ minutes instead of 3 seconds.
#
# By declaring ARG after the conda layer, only the lightweight layers below
# (ENV, LABEL, CMD) are rebuilt when the commit hash changes.
ARG SERVER_VERSION

# Set working directory
WORKDIR /app

# Set environment variable & labels (final layer, inexpensive to rebuild)
ENV SERVER_VERSION=$SERVER_VERSION
LABEL maintainer="endolith" \
      description="USGS LIDAR tile server for generating DSM tiles from 3DEP data" \
      git-commit="$SERVER_VERSION" \
      vertical-datum="All sources convert to NAVD88 metres (EPSG:5703), or the local tidal datum in US territories; PROJ geoid/EGM2008/VERTCON grids are bundled" \
      vertical-fallback="Datasets with unverified or mixed vertical datums are skipped with a warning; rendering fails if coverage would be lost"

# Activate the conda environment and run the Lambda handler
# Use conda activate instead of conda run to avoid the wrapper that's causing EOFError
CMD ["/bin/bash", "-c", "source /opt/conda/etc/profile.d/conda.sh && conda activate lidar && python -m awslambdaric lidar_tile_generator.lambda_handler"]
