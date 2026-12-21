"""Workspace snapshots expose the shared application summary policy."""

from app.api import workspace
from app.services.applications.status import application_stats

def test_application_counts_share_one_domain_policy():
    applications = [
        {"status": "interested"},
        {"status": "tailored"},
        {"status": "applied", "tailored_run_id": "run-1"},
        {"status": None},
    ]
    assert workspace.application_stats is application_stats
    assert application_stats(applications) == {
        "total": 4,
        "by_status": {"interested": 2, "tailored": 1, "applied": 1},
        "tailored": 2,
    }
    assert application_stats([]) == {"total": 0, "by_status": {}, "tailored": 0}
