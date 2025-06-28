FROM continuumio/miniconda3

# Copy environment file
COPY environment.yml /tmp/environment.yml

# Create environment from file
RUN conda env create -f /tmp/environment.yml

# Make RUN commands use the new environment
SHELL ["conda", "run", "-n", "lidar", "/bin/bash", "-c"]

# Install AWS Lambda Runtime Interface Client
RUN conda run -n lidar pip install awslambdaric

# Copy your code and test script
COPY lidar_dsm_tile_server.py /app/lidar_dsm_tile_server.py
COPY test_local.py /app/test_local.py

# Set working directory
WORKDIR /app

# Use Lambda Runtime Interface Client as the entrypoint
# This works for both local RIE testing and AWS Lambda
CMD ["conda", "run", "-n", "lidar", "python", "-m", "awslambdaric", "lidar_dsm_tile_server.lambda_handler"]
