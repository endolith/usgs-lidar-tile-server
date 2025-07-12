FROM continuumio/miniconda3

# Copy environment file
COPY environment.yml /tmp/environment.yml

# Create environment from file
RUN conda env create -f /tmp/environment.yml

# Make RUN commands use the new environment
SHELL ["conda", "run", "-n", "lidar", "/bin/bash", "-c"]

# Install AWS Lambda Runtime Interface Client
RUN conda run -n lidar pip install awslambdaric

# Copy your code
COPY lidar_tile_generator.py /app/lidar_tile_generator.py

# Set working directory
WORKDIR /app

# Activate the conda environment and run the Lambda handler
# Use conda activate instead of conda run to avoid the wrapper that's causing EOFError
CMD ["/bin/bash", "-c", "source /opt/conda/etc/profile.d/conda.sh && conda activate lidar && python -m awslambdaric lidar_tile_generator.lambda_handler"]
