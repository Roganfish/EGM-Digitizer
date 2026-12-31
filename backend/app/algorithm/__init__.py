"""Public content-driven intracardiac EGM digitization primitives."""

# Step 1. Expose the signal types and digitization entry point through the package API.
from .config import AMPLITUDE_UNIT, OUTPUT_FS_HZ
from .digitizer import digitize_image
from .models import (
    CalibrationError,
    DigitizationError,
    DigitizationResult,
    LeadCountMismatchError,
    LeadSignal,
    TraceCoordinates,
    WaveformExtractionError,
)

__all__ = [
    "AMPLITUDE_UNIT",
    "OUTPUT_FS_HZ",
    "CalibrationError",
    "DigitizationError",
    "DigitizationResult",
    "LeadCountMismatchError",
    "LeadSignal",
    "TraceCoordinates",
    "WaveformExtractionError",
    "digitize_image",
]
