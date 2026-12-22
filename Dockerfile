# Use official Python runtime as base image
FROM python:3.12-slim

# Set working directory in container
WORKDIR /app

# Install system dependencies for pandas, numpy, scipy, matplotlib
RUN apt-get update && apt-get install -y \
    gcc \
    g++ \
    gfortran \
    libopenblas-dev \
    liblapack-dev \
    && rm -rf /var/lib/apt/lists/*

# Copy requirements file
COPY requirements.txt .

# Install Python dependencies
RUN pip install --no-cache-dir -r requirements.txt

# Install Flask, Gunicorn, and scikit-learn for analysis
RUN pip install --no-cache-dir flask gunicorn scikit-learn

# Copy application code
# Only copy necessary files - not the entire workspace
COPY app.py .
COPY schema.py .
COPY ingest_experiment.py .
COPY phase_plotting.py .
COPY templates/ ./templates/
COPY static/ ./static/

# Create directory for database
RUN mkdir -p /app/data

# Copy existing database to container (will be used as initial/default database)
COPY phase_diagrams.db /app/data/phase_diagrams.db

# Set environment variables
ENV FLASK_APP=app.py
ENV PYTHONUNBUFFERED=1

# Expose port 5003
EXPOSE 5003

# Run the application with Gunicorn for production
CMD ["gunicorn", "--bind", "0.0.0.0:5003", "--workers", "2", "--timeout", "300", "app:app"]
