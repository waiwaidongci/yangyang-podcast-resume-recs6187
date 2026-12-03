"""Map catalogue, playback, preference and queue actions."""

from . import catalogue, eligibility, interests, progress, queue


def configure(db):
    for module in (catalogue, progress, interests):
        module.configure(db)


ACTIONS = {
    "create-story": catalogue.add_story,
    "publish-episode": catalogue.add_release,
    "episode": catalogue.show,
    "story-editions": catalogue.editions,
    "release-coverage": catalogue.release_coverage,
    "series-catalogue": catalogue.series_catalogue,
    "withdraw-episode": catalogue.withdraw,
    "record-playback": progress.write,
    "listening-status": progress.status,
    "playback-timeline": progress.timeline,
    "map-playback": progress.compare_releases,
    "listening-summary": progress.participation,
    "recent-series": progress.recent_series,
    "publish-profile": interests.publish,
    "listener-profile": interests.read,
    "profile-revisions": interests.revisions,
    "compare-profiles": interests.compare,
    "interest-taste": interests.taste,
    "check-edition": eligibility.diagnostic,
    "eligible-episodes": eligibility.slate,
    "story-prerequisites": eligibility.prerequisites,
    "series-access": eligibility.series_access,
    "verify-listening-queue": eligibility.verify_queue,
    "resume-queue": queue.recommend,
    "queue-explanation": queue.explain,
    "queue-groups": queue.partition,
    "compare-queue": queue.compare,
    "listening-plan": queue.listening_plan,
}
