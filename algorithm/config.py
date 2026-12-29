"""Stable scientific output contracts for the EGM digitization pipeline."""

# Step 1. Set the default sampling rate, time per grid square, and amplitude unit.
OUTPUT_FS_HZ = 500
SECONDS_PER_SMALL_GRID = 0.04
AMPLITUDE_UNIT = "grid_division"

# Step 2. Identify the processing pipeline in the health response.
PIPELINE_VERSION = "content-geometry-v27"
