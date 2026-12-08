"""Exercise the statistics API end to end: roles, compute, publish, drill-down."""

from datetime import date

import pytest
from fastapi.testclient import TestClient

from core.access import issue
from core.db import transaction
from main import app
from tests.conftest import DOMAIN_TABLES
from tests.helpers import add_cohort, add_plan, make_catalog

ADMIN = {"Authorization": f"Bearer {issue({'id': 1})}"}
OPERATOR = {"Authorization": f"Bearer {issue({'id': 2})}"}
VIEWER = {"Authorization": f"Bearer {issue({'id': 3})}"}
COMPUTE = {"season": "2027-Q1", "day_from": "2027-01-01", "day_to": "2027-03-31"}


@pytest.fixture()
def api():
    with TestClient(app) as client:
        with transaction() as conn:
            conn.execute(f"TRUNCATE {', '.join(DOMAIN_TABLES)} CASCADE")
        yield client
    with transaction() as conn:
        conn.execute(f"TRUNCATE {', '.join(DOMAIN_TABLES)} CASCADE")


def seed_booking():
    with transaction() as conn:
        make_catalog(conn, slots_per_lesson=(540, 600))
        add_cohort(conn, "API-1", ["water", "plants"], lessons_wanted=2)
        add_plan(conn, "API-1", ["S-WATER-0"], "booked")
        add_cohort(conn, "API-2", ["animals"], lessons_wanted=3, day=date(2027, 2, 3))


def test_compute_publish_and_drilldown(api):
    seed_booking()
    created = api.post("/stats/demand-gap/compute", json=COMPUTE, headers=OPERATOR)
    assert created.status_code == 200, created.text
    body = created.json()
    assert body["state"] == "draft"
    assert body["cohorts_total"] == 2
    assert body["requested_sessions"] == 5
    assert body["scheduled_sessions"] == 1

    denied = api.post("/stats/demand-gap/2027-Q1/publish", headers=OPERATOR)
    assert denied.status_code == 403
    published = api.post("/stats/demand-gap/2027-Q1/publish", headers=ADMIN)
    assert published.status_code == 200
    assert published.json()["version"] == 1

    overview = api.get("/stats/demand-gap/2027-Q1", headers=VIEWER).json()
    assert overview["published"]["fulfillment"] == pytest.approx(0.2)
    assert overview["draft"] is None
    interests = {row["interest"]: row for row in overview["published"]["interests"]}
    assert interests["animals"]["gap_sessions"] == 3
    assert interests["plants"]["gap_sessions"] == 1

    cohorts = api.get("/stats/demand-gap/2027-Q1/cohorts", headers=VIEWER).json()
    assert cohorts["state"] == "published"
    assert {row["cohort_code"] for row in cohorts["cohorts"]} == {"API-1", "API-2"}

    one = api.get("/stats/demand-gap/2027-Q1/cohorts/API-2", headers=VIEWER).json()
    assert one["requested_sessions"] == 3
    assert one["scheduled_sessions"] == 0
    assert one["interest_shortfalls"] == {"animals": 3}

    listing = api.get("/stats/demand-gap", headers=VIEWER).json()
    assert [row["season"] for row in listing["reports"]] == ["2027-Q1"]

    missing = api.get("/stats/demand-gap/2027-Q1/cohorts/GHOST-9", headers=VIEWER)
    assert missing.status_code == 404


def test_compute_requires_operator_role(api):
    assert api.post("/stats/demand-gap/compute", json=COMPUTE, headers=VIEWER).status_code == 403
    assert api.post("/stats/demand-gap/compute", json=COMPUTE).status_code == 401


def test_compute_validates_window_and_season(api):
    bad_window = {**COMPUTE, "day_from": "2027-03-31", "day_to": "2027-01-01"}
    assert api.post("/stats/demand-gap/compute", json=bad_window, headers=OPERATOR).status_code == 422
    bad_season = {**COMPUTE, "season": "2027-Q5"}
    assert api.post("/stats/demand-gap/compute", json=bad_season, headers=OPERATOR).status_code == 422
    assert api.get("/stats/demand-gap/27-Q1", headers=VIEWER).status_code == 422


def test_unknown_season_is_404(api):
    assert api.get("/stats/demand-gap/2027-Q1/cohorts", headers=VIEWER).status_code == 404
    assert api.post("/stats/demand-gap/2027-Q1/publish", headers=ADMIN).status_code == 409
