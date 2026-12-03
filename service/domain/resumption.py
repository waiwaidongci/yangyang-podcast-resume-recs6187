"""Resume-position facade: segment merge coverage and queue read-back."""

from . import queue, segments
from .progress import compare_releases, resume_for_release

first_unheard = segments.first_unheard
merge_intervals = segments.merge_ranges
coverage = segments.coverage_action
story_coverage = segments.story_coverage
resume_queue = queue.recommend
resume_readback = queue.resume_readback
queue_groups = queue.partition
map_playback = compare_releases

__all__ = [
    "first_unheard", "merge_intervals", "coverage", "story_coverage",
    "resume_for_release", "resume_queue", "resume_readback",
    "queue_groups", "map_playback",
]
