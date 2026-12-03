"""Facade for the re-cut takeover feature.

The canonical implementation lives in :mod:`service.domain.segments`
(alignment + interval merge), :mod:`service.domain.progress` (interval ledger)
and :mod:`service.domain.clearance` (放行 ledger).  This module exposes short
domain names used by the recut workflow so callers can depend on the feature
vocabulary directly.
"""

from . import clearance, progress, segments

# Segment alignment registration.
register_alignment = segments.publish_map
mark_aligned_segments = segments.publish_map
publish_segment_map = segments.publish_map
replace_edition = segments.replace_edition
get_segment_map = segments.get_map
segment_map_report = segments.show_map

# Interval geometry and coverage.
merge_listening_intervals = segments.merge_ranges
merge_intervals = segments.merge_ranges
map_interval_to_new = segments.map_range
first_unheard_position = segments.first_unheard
coverage_for_release = segments.story_coverage
coverage_report = segments.coverage_action

# Actual-listening ledger and offline backfill.
record_listening_interval = progress.record_listening
report_listening_intervals = progress.backfill_listening
backfill_listening = progress.backfill_listening
list_listening_intervals = progress.intervals_read
resume_for_release = progress.resume_for_release

# Clearance / 放行.
clear_successor = clearance.clear_episode
admit_successor = clearance.clear_episode
list_clearances = clearance.list_clearances
clearance_for = clearance.get

__all__ = [
    "register_alignment", "mark_aligned_segments", "publish_segment_map",
    "replace_edition", "get_segment_map", "segment_map_report",
    "merge_listening_intervals", "merge_intervals", "map_interval_to_new",
    "first_unheard_position", "coverage_for_release", "coverage_report",
    "record_listening_interval", "report_listening_intervals",
    "backfill_listening", "list_listening_intervals", "resume_for_release",
    "clear_successor", "admit_successor", "list_clearances", "clearance_for",
]
