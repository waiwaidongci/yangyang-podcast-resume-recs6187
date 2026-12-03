"""Offline backfill facade for genuine listening intervals."""

from .progress import (
    add_interval,
    backfill_listening,
    intervals_read,
    record_listening,
)

backfill = backfill_listening
upload_intervals = backfill_listening
report_intervals = backfill_listening
record_interval = record_listening
read_intervals = intervals_read

__all__ = [
    "add_interval", "backfill_listening", "backfill", "upload_intervals",
    "report_intervals", "record_listening", "record_interval",
    "intervals_read", "read_intervals",
]
