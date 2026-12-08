"""Seed helpers: register cohorts, lessons, slots and booking states directly."""

from datetime import date, timedelta

DAY = date(2027, 1, 12)  # inside 2027-Q1


def add_lesson(conn, code, tags, **overrides):
    row = {
        "title": code, "venue": "lab", "theme": "water", "age_min": 5, "age_max": 18,
        "step_free": True, **overrides,
    }
    conn.execute(
        """INSERT INTO wild_lessons(code,title,venue,theme,interest_tags,age_min,age_max,step_free)
           VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
        (code, row["title"], row["venue"], row["theme"], tags,
         row["age_min"], row["age_max"], row["step_free"]),
    )


def add_slot(conn, code, lesson, day=DAY, starts=540, capacity=48):
    conn.execute(
        """INSERT INTO wild_slots(code,lesson_code,session_day,starts,ends,capacity,open)
           VALUES (%s,%s,%s,%s,%s,%s,true)""",
        (code, lesson, day, starts, starts + 45, capacity),
    )


def add_cohort(conn, code, tags, lessons_wanted=2, day=DAY, party=10):
    conn.execute(
        """INSERT INTO wild_cohorts(code,school,session_day,party_size,youngest,oldest,
                   arrival_minute,departure_minute,step_free,interest_tags,lesson_count)
           VALUES (%s,%s,%s,%s,8,10,510,720,true,%s,%s)""",
        (code, f"学校{code}", day, party, tags, lessons_wanted),
    )


def add_plan(conn, cohort, slot_codes, state, released=False):
    plan = conn.execute(
        "INSERT INTO wild_plans(cohort_code) VALUES (%s) RETURNING id", (cohort,),
    ).fetchone()
    if state != "queued":
        conn.execute(
            """UPDATE wild_plans SET state=%s, ranking='{}',
                      booked_at=CASE WHEN %s IN ('booked','released') THEN now() END,
                      released_at=CASE WHEN %s='released' THEN now() END,
                      release_reason=CASE WHEN %s='released' THEN '测试释放' END
               WHERE id=%s""",
            (state, state, state, state, plan["id"]),
        )
    for position, slot in enumerate(slot_codes, start=1):
        conn.execute(
            """INSERT INTO wild_plan_slots(plan_id,slot_code,position,relevance)
               VALUES (%s,%s,%s,8.0)""",
            (plan["id"], slot, position),
        )
        conn.execute(
            "INSERT INTO wild_reservations(plan_id,slot_code,headcount,released_at)"
            " VALUES (%s,%s,10,%s)",
            (plan["id"], slot, "now()" if released else None),
        )
    return plan["id"]


def make_catalog(conn, lesson_count=4, slots_per_lesson=(), day=DAY):
    """Create one lesson per interest plus slots at the given start minutes."""
    lessons = {}
    for index, interest in enumerate(("water", "plants", "animals", "fieldwork")[:lesson_count]):
        code = f"L-{interest.upper()}"
        add_lesson(conn, code, [interest])
        lessons[interest] = code
        for offset, starts in enumerate(slots_per_lesson):
            add_slot(conn, f"S-{interest.upper()}-{offset}", code, day=day, starts=starts)
    return lessons


def season_window(quarter_start):
    return quarter_start, quarter_start + timedelta(days=89)
