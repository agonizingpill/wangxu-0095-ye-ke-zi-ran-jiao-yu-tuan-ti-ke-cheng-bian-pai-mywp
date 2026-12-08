"""Scale check: 300 cohorts and 100 slots must produce the report within 3 seconds."""

import time
from datetime import date, timedelta

from domain import stats
from tests.helpers import add_cohort, add_lesson, add_plan, add_slot

Q1_START, Q1_END = date(2027, 1, 1), date(2027, 3, 31)
BASE_DAY = date(2027, 1, 4)
INTERESTS = ("water", "plants", "animals", "fieldwork")


def seed_scale(conn, cohorts=300, days=10, slots_per_day=10):
    for index, interest in enumerate(INTERESTS):
        add_lesson(conn, f"PERF-L-{index}", [interest])
    for day_offset in range(days):
        day = BASE_DAY + timedelta(days=day_offset)
        for slot_index in range(slots_per_day):
            add_slot(
                conn, f"PS-{day_offset}-{slot_index}", f"PERF-L-{slot_index % 4}",
                day=day, starts=480 + slot_index * 50,
            )
    booked = 0
    for i in range(cohorts):
        code = f"PERF-{i:03d}"
        tags = sorted({INTERESTS[i % 4], INTERESTS[(i + 1) % 4]} | ({INTERESTS[(i + 2) % 4]} if i % 3 else set()))
        add_cohort(
            conn, code, tags, lessons_wanted=2 + i % 2,
            day=BASE_DAY + timedelta(days=i % days),
        )
        if i % 5:  # 80% of cohorts hold a booked plan, the rest are unscheduled
            day_offset = i % days
            first = i % (slots_per_day - 2)
            add_plan(conn, code, [f"PS-{day_offset}-{first}", f"PS-{day_offset}-{first + 1}"], "booked")
            booked += 1
    return booked


def test_three_hundred_cohorts_compute_under_three_seconds(conn):
    booked = seed_scale(conn)

    started = time.perf_counter()
    report = stats.compute(conn, "2027-Q1", Q1_START, Q1_END, actor=1)
    elapsed = time.perf_counter() - started

    assert elapsed < 3.0
    assert report["cohorts_total"] == 300
    assert report["requested_sessions"] == sum(2 + i % 2 for i in range(300))
    assert report["scheduled_sessions"] == booked * 2

    rows = stats.cohort_rows(conn, "2027-Q1", "draft")["cohorts"]
    assert len(rows) == 300
    for row in rows:  # every group's gap lands only on its own interests and sums to its shortfall
        assert sum(row["interest_shortfalls"].values()) == row["shortfall"]
        assert set(row["interest_shortfalls"]) <= set(row["interest_tags"])

    view = stats.overview(conn, "2027-Q1")["draft"]
    gap_total = sum(item["gap_sessions"] for item in view["interests"])
    assert gap_total == sum(row["shortfall"] for row in rows)
