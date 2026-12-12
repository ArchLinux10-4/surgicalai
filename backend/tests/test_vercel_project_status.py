"""Project rows must follow the same newest v6 deployment deploy-watch uses."""
from routers.vercel import index_newest_deployments, project_summary


def test_newest_deployment_wins_over_a_stale_cached_preview():
    project = {
        "id": "prj_1",
        "name": "surgicalai",
        "framework": "vite",
        "updatedAt": 1,
        "latestDeployments": [{
            "readyState": "BUILDING",
            "url": "surgicalai-ha3i2qyfc-archlinux10-4s-projects.vercel.app",
            "createdAt": 1_700_000_000_000,
        }],
    }
    live = {
        "projectId": "prj_1",
        "state": "READY",
        "url": "surgicalai-alpha.vercel.app",
        "created": 1_700_000_360_000,
    }
    row = project_summary(project, live)
    assert row["latest_state"] == "READY"
    assert row["latest_url"] == "surgicalai-alpha.vercel.app"
    assert row["latest_created"] == 1_700_000_360_000
    assert row["framework"] == "vite"


def test_first_deployment_per_project_is_the_newest():
    rows = [
        {"projectId": "prj_1", "state": "READY", "url": "new.example"},
        {"projectId": "prj_1", "state": "BUILDING", "url": "old.example"},
        {"projectId": "prj_2", "state": "ERROR", "url": "other.example"},
    ]
    index = index_newest_deployments(rows)
    assert index["prj_1"]["url"] == "new.example"
    assert index["prj_2"]["state"] == "ERROR"


def test_missing_live_row_falls_back_to_the_cached_deployment():
    project = {
        "id": "prj_1",
        "name": "surgicalai",
        "latestDeployments": [{"state": "QUEUED", "url": "cached.example", "createdAt": 5}],
    }
    row = project_summary(project, None)
    assert row["latest_state"] == "QUEUED"
    assert row["latest_url"] == "cached.example"
    assert row["latest_created"] == 5
