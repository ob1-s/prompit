"""
Shared utility functions and constants for Prompit.
"""

# Default limit for file ingestion (1 MB)
MAX_FILE_BYTES = 1024 * 1024


def format_bytes(size: int) -> str:
    """Format an integer byte count into a human-readable string (B, KB, MB, GB)."""
    if size < 1024:
        return f"{size} B"
    elif size < 1024 * 1024:
        return f"{size / 1024:.1f} KB"
    elif size < 1024 * 1024 * 1024:
        return f"{size / (1024 * 1024):.1f} MB"
    else:
        return f"{size / (1024 * 1024 * 1024):.1f} GB"
