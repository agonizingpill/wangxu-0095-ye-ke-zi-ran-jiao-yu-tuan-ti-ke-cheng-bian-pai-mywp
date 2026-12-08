"""Verify the demand-gap statistics: coverage, idempotency, publish immutability, speed."""

from datetime import date

import psycopg
import pytest

from core.errors import DomainError
from domain import stats
from tests.helpers import DAY, add_cohort, add_plan, make_catalog

Q1_START, Q1_END = date(2027, 1, 1), date(2027, 3, 31)


def compute(conn, season="2027-Q1"):
    return stats.compute(conn, season, Q1_START, Q1_END, actor=1)


def test_unscheduled_and_partial_groups_all_counted(conn):
    make_catalog(conn, slots_per_lesson=(540, 600))
    add_cohort(conn, "FULL-1", ["water", "plants"], lessons_wanted=2)
    add_plan(conn, "FULL-1", ["S-WATER-0", "S-PLANTS-0"], "booked")
    add_cohort(conn, "PART-1", ["water", "animals"], lessons_wanted=3)
    add_plan(conn, "PART-1", ["S-WATER-1"], "review")  # proposal only, not delivered
    add_cohort(conn, "NONE-1", ["fieldwork"], lessons_wanted=2)  # never planned
    add_cohort(conn, "NONE-2", ["plants", "animals"], lessons_wanted=2)  # late registration

    report = compute(conn)

    assert report["cohorts_total"] == 4
    assert report["requested_sessions"] == 2 + 3 + 2 + 2
    assert report["scheduled_sessions"] == 2  # only the booked plan counts
    assert report["fulfillment"] == round(2 / 9, 4)

    rows = {row["cohort_code"]: row for row in stats.cohort_rows(conn, "2027-Q1", "draft")["cohorts"]}
    assert rows["FULL-1"]["scheduled_sessions"] == 2
    assert rows["FULL-1"]["shortfall"] == 0
    assert rows["FULL-1"]["unmet_interests"] == []
    assert rows["PART-1"]["scheduled_sessions"] == 0
    assert rows["PART-1"]["shortfall"] == 3
    assert rows["NONE-1"]["shortfall"] == 2
    assert rows["NONE-2"]["shortfall"] == 2


def test_shortfall_lands_only_on_registered_interests_and_sums_up(conn):
    make_catalog(conn, slots_per_lesson=(540, 600))
    add_cohort(conn, "GAP-1", ["water", "plants", "animals"], lessons_wanted=3)
    add_plan(conn, "GAP-1", ["S-WATER-0"], "booked")  # covers water, 2 sessions missing
    add_cohort(conn, "GAP-2", ["plants", "animals", "fieldwork"], lessons_wanted=2)
    add_cohort(conn, "GAP-3", ["water"], lessons_wanted=3)
    add_plan(conn, "GAP-3", ["S-WATER-1"], "booked")  # interest met, still 2 sessions short

    compute(conn)
    rows = {row["cohort_code"]: row for row in stats.cohort_rows(conn, "2027-Q1", "draft")["cohorts"]}

    gap1 = rows["GAP-1"]
    assert gap1["unmet_interests"] == ["animals", "plants"]
    assert sum(gap1["interest_shortfalls"].values()) == gap1["shortfall"] == 2
    assert set(gap1["interest_shortfalls"]) <= set(gap1["interest_tags"])
    assert gap1["interest_shortfalls"] == {"animals": 1, "plants": 1}

    gap2 = rows["GAP-2"]
    assert sum(gap2["interest_shortfalls"].values()) == gap2["shortfall"] == 2
    assert set(gap2["interest_shortfalls"]) <= set(gap2["interest_tags"])

    gap3 = rows["GAP-3"]  # all interests met: the remaining demand stays on its own interest
    assert gap3["unmet_interests"] == []
    assert gap3["interest_shortfalls"] == {"water": 2}


def test_released_and_rebooked_cohort_not_double_counted(conn):
    make_catalog(conn, slots_per_lesson=(540, 600, 660))
    add_cohort(conn, "MOVE-1", ["water"], lessons_wanted=2)
    add_plan(conn, "MOVE-1", ["S-WATER-0", "S-WATER-1"], "released")
    add_plan(conn, "MOVE-1", ["S-WATER-2"], "review")
    add_plan(conn, "MOVE-1", ["S-WATER-0", "S-WATER-1"], "booked")

    report = compute(conn)
    assert report["scheduled_sessions"] == 2  # released seats and proposals never add up

    row = stats.cohort_row(conn, "2027-Q1", "MOVE-1", "draft")
    assert row["scheduled_sessions"] == 2
    assert row["shortfall"] == 0


def test_interest_gaps_and_recommendations(conn):
    make_catalog(conn, slots_per_lesson=(540,))
    add_cohort(conn, "AGR-1", ["water", "plants"], lessons_wanted=2)
    add_plan(conn, "AGR-1", ["S-WATER-0"], "booked")
    add_cohort(conn, "AGR-2", ["plants", "animals"], lessons_wanted=2)
    add_cohort(conn, "AGR-3", ["animals"], lessons_wanted=3)

    compute(conn)
    view = stats.overview(conn, "2027-Q1")["draft"]
    by_interest = {row["interest"]: row for row in view["interests"]}

    assert by_interest["water"]["gap_sessions"] == 0
    assert by_interest["plants"]["gap_sessions"] == 2  # 1 from AGR-1 + 1 from AGR-2
    assert by_interest["animals"]["gap_sessions"] == 4  # 1 from AGR-2 + 3 from AGR-3
    assert by_interest["fieldwork"]["groups_total"] == 0

    assert view["recommendations"][0] == {"interest": "animals", "gap_sessions": 4, "priority": 1}
    assert view["recommendations"][1] == {"interest": "plants", "gap_sessions": 2, "priority": 2}
    assert all(item["gap_sessions"] > 0 for item in view["recommendations"])


def test_same_batch_retry_is_idempotent(conn):
    make_catalog(conn, slots_per_lesson=(540,))
    add_cohort(conn, "IDEM-1", ["water", "plants"], lessons_wanted=2)
    add_plan(conn, "IDEM-1", ["S-WATER-0"], "booked")
    add_cohort(conn, "IDEM-2", ["animals"], lessons_wanted=3)

    first = compute(conn)
    second = compute(conn)

    assert first["report_id"] == second["report_id"]
    assert first["requested_sessions"] == second["requested_sessions"] == 5
    assert first["scheduled_sessions"] == second["scheduled_sessions"] == 1
    rows = stats.cohort_rows(conn, "2027-Q1", "draft")["cohorts"]
    assert len(rows) == 2  # retried batch replaced the draft instead of duplicating it
    assert sum(row["scheduled_sessions"] for row in rows) == 1


def test_publish_then_late_registration_never_changes_published(conn):
    make_catalog(conn, slots_per_lesson=(540,))
    add_cohort(conn, "PUB-1", ["water"], lessons_wanted=2)
    add_plan(conn, "PUB-1", ["S-WATER-0"], "booked")
    compute(conn)

    published = stats.publish(conn, "2027-Q1", actor=1)
    assert published["version"] == 1
    assert published["state"] == "published"

    add_cohort(conn, "PUB-LATE", ["water", "animals"], lessons_wanted=3)  # 晚补登
    draft = compute(conn)
    assert draft["version"] == 2
    assert draft["cohorts_total"] == 2

    view = stats.overview(conn, "2027-Q1")
    assert view["published"]["cohorts_total"] == 1  # published numbers frozen
    assert view["published"]["requested_sessions"] == 2
    assert view["draft"]["cohorts_total"] == 2
    assert view["draft"]["requested_sessions"] == 5

    republished = stats.publish(conn, "2027-Q1", actor=1)
    assert republished["version"] == 2
    view = stats.overview(conn, "2027-Q1")
    assert view["published"]["cohorts_total"] == 2
    assert view["draft"] is None

    old = stats.version_view(conn, "2027-Q1", 1)
    assert old["state"] == "superseded"
    assert old["cohorts_total"] == 1  # history stays readable and unchanged


def test_failed_publish_keeps_old_version(conn):
    make_catalog(conn, slots_per_lesson=(540,))
    add_cohort(conn, "KEEP-1", ["water"], lessons_wanted=2)
    compute(conn)
    stats.publish(conn, "2027-Q1", actor=1)

    with pytest.raises(DomainError) as failure:
        stats.publish(conn, "2027-Q1", actor=1)  # no draft waiting
    assert failure.value.status == 409

    view = stats.overview(conn, "2027-Q1")
    assert view["published"]["version"] == 1  # old version still the published one
    assert view["published"]["cohorts_total"] == 1


def test_published_rows_are_immutable_at_db_level(conn):
    make_catalog(conn, slots_per_lesson=(540,))
    add_cohort(conn, "LOCK-1", ["water"], lessons_wanted=2)
    compute(conn)
    stats.publish(conn, "2027-Q1", actor=1)
    report_id = conn.execute(
        "SELECT id FROM wild_stat_reports WHERE season='2027-Q1' AND state='published'"
    ).fetchone()["id"]

    with pytest.raises(psycopg.errors.RaiseException):
        with conn.transaction():
            conn.execute(
                "UPDATE wild_stat_cohorts SET scheduled_sessions=2 WHERE report_id=%s",
                (report_id,),
            )
    with pytest.raises(psycopg.errors.RaiseException):
        with conn.transaction():
            conn.execute("DELETE FROM wild_stat_cohorts WHERE report_id=%s", (report_id,))
    with pytest.raises(psycopg.errors.RaiseException):
        with conn.transaction():
            conn.execute(
                "UPDATE wild_stat_interests SET gap_sessions=0 WHERE report_id=%s", (report_id,),
            )
    with pytest.raises(psycopg.errors.RaiseException):
        with conn.transaction():
            conn.execute(
                "UPDATE wild_stat_reports SET scheduled_sessions=0 WHERE id=%s", (report_id,),
            )
    with pytest.raises(psycopg.errors.RaiseException):
        with conn.transaction():
            conn.execute("DELETE FROM wild_stat_reports WHERE id=%s", (report_id,))

    row = stats.cohort_row(conn, "2027-Q1", "LOCK-1", "published")
    assert row["scheduled_sessions"] == 0  # untouched after every attempt


def test_empty_season_computes_and_publishes(conn):
    report = compute(conn, season="2027-Q2")
    assert report["cohorts_total"] == 0
    assert report["fulfillment"] is None
    published = stats.publish(conn, "2027-Q2", actor=1)
    assert published["version"] == 1
