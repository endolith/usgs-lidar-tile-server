FROM continuumio/miniconda3

# Copy environment file (first layer that can benefit from caching)
COPY environment.yml /tmp/environment.yml

# Create environment from file (heavy layer - should be cached)
RUN conda env create -f /tmp/environment.yml

# Make RUN commands use the new environment
SHELL ["conda", "run", "-n", "lidar", "/bin/bash", "-c"]

# Install AWS Lambda Runtime Interface Client (light layer)
RUN conda run -n lidar pip install awslambdaric

# Prebuild Matplotlib's font list so cold starts do not scan all system fonts.
# The module copies this cache into the writable cache directory at runtime.
RUN mkdir -p /opt/matplotlib-cache && \
    MPLCONFIGDIR=/opt/matplotlib-cache python -c "import matplotlib.font_manager"

# Copy your code
COPY lidar_tile_generator.py /app/lidar_tile_generator.py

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
      git-commit="$SERVER_VERSION"

# Activate the conda environment and run the Lambda handler
# Use conda activate instead of conda run to avoid the wrapper that's causing EOFError
CMD ["/bin/bash", "-c", "source /opt/conda/etc/profile.d/conda.sh && conda activate lidar && python -m awslambdaric lidar_tile_generator.lambda_handler"]
