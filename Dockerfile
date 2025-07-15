FROM continuumio/miniconda3

# Copy environment file
COPY environment.yml /tmp/environment.yml

# Create environment from file
RUN conda env create -f /tmp/environment.yml

# Make RUN commands use the new environment
SHELL ["conda", "run", "-n", "lidar", "/bin/bash", "-c"]

# Copy your code and test script
COPY lidar_dsm_tile_server.py /app/lidar_dsm_tile_server.py
COPY test_local.py /app/test_local.py

# Set working directory
WORKDIR /app

# Set entrypoint for local testing - run the test script
CMD ["conda", "run", "-n", "lidar", "python", "test_local.py"]
