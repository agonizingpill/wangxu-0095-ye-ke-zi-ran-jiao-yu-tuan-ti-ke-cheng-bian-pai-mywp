"""Aggregate registered demand against booked sessions into publishable gap reports."""

from collections import defaultdict

from psycopg.types.json import Jsonb

from core.errors import DomainError
from domain.contracts import Interest

INTERESTS = tuple(interest.value for interest in Interest)


def distribute(shortfall: int, targets: list[str]) -> dict[str, int]:
    """Spread a cohort's missing sessions over its own interests, summing to the shortfall."""
    shares = {}
    if shortfall > 0 and targets:
        base, extra = divmod(shortfall, len(targets))
        for index, tag in enumerate(sorted(targets)):
            share = base + (1 if index < extra else 0)
            if share:
                shares[tag] = share
    return shares


def _delivered_sessions(conn, day_from, day_to):
    rows = conn.execute(
        """SELECT p.cohort_code, l.interest_tags
           FROM wild_plans p
           JOIN wild_plan_slots ps ON ps.plan_id=p.id
           JOIN wild_slots s ON s.code=ps.slot_code
           JOIN wild_lessons l ON l.code=s.lesson_code
           JOIN wild_reservations r ON r.plan_id=ps.plan_id AND r.slot_code=ps.slot_code
           WHERE p.state='booked' AND r.released_at IS NULL
             AND s.session_day BETWEEN %s AND %s
           ORDER BY p.cohort_code, ps.position""",
        (day_from, day_to),
    ).fetchall()
    booked = defaultdict(list)
    for row in rows:
        booked[row["cohort_code"]].append(set(row["interest_tags"]))
    return booked


def build_report(conn, day_from, day_to):
    """Read cohorts, plans and the slot catalog into per-cohort and per-interest rows."""
    cohorts = conn.execute(
        """SELECT code,school,session_day,party_size,interest_tags,lesson_count
           FROM wild_cohorts WHERE session_day BETWEEN %s AND %s ORDER BY code""",
        (day_from, day_to),
    ).fetchall()
    booked = _delivered_sessions(conn, day_from, day_to)

    interests = {
        tag: {"groups_total": 0, "requested_sessions": 0, "scheduled_sessions": 0, "gap_sessions": 0}
        for tag in INTERESTS
    }
    rows, requested_total, scheduled_total = [], 0, 0
    for group in cohorts:
        tags = sorted(group["interest_tags"])
        sessions = booked.get(group["code"], [])
        requested, scheduled = group["lesson_count"], len(sessions)
        shortfall = max(requested - scheduled, 0)
        covered = set().union(*(session.intersection(tags) for session in sessions)) if sessions else set()
        unmet = sorted(set(tags) - covered)
        shares = distribute(shortfall, unmet or tags)
        for tag in tags:
            stat = interests[tag]
            stat["groups_total"] += 1
            stat["requested_sessions"] += requested
            stat["scheduled_sessions"] += sum(tag in session for session in sessions)
            stat["gap_sessions"] += shares.get(tag, 0)
        rows.append({
            "cohort_code": group["code"], "school": group["school"],
            "session_day": group["session_day"], "party_size": group["party_size"],
            "requested_sessions": requested, "scheduled_sessions": scheduled,
            "shortfall": shortfall, "interest_tags": tags, "unmet_interests": unmet,
            "interest_shortfalls": shares,
        })
        requested_total += requested
        scheduled_total += scheduled

    recommendations = [
        {"interest": tag, "gap_sessions": stat["gap_sessions"], "priority": rank}
        for rank, (tag, stat) in enumerate(
            sorted(
                ((tag, stat) for tag, stat in interests.items() if stat["gap_sessions"] > 0),
                key=lambda item: (-item[1]["gap_sessions"], item[0]),
            ),
            start=1,
        )
    ]
    totals = {
        "cohorts_total": len(cohorts),
        "requested_sessions": requested_total,
        "scheduled_sessions": scheduled_total,
        "fulfillment": round(scheduled_total / requested_total, 4) if requested_total else None,
    }
    return rows, interests, recommendations, totals


def compute(conn, season, day_from, day_to, actor):
    """Replace the season draft in one transaction so a retried batch never double-counts."""
    conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"wild-stats:{season}",))
    rows, interests, recommendations, totals = build_report(conn, day_from, day_to)

    report = conn.execute(
        "SELECT id, version FROM wild_stat_reports WHERE season=%s AND state='draft' FOR UPDATE",
        (season,),
    ).fetchone()
    if report is None:
        version = conn.execute(
            "SELECT COALESCE(MAX(version),0)+1 AS next FROM wild_stat_reports WHERE season=%s",
            (season,),
        ).fetchone()["next"]
        report = conn.execute(
            """INSERT INTO wild_stat_reports(season,day_from,day_to,version,computed_by)
               VALUES (%s,%s,%s,%s,%s) RETURNING id, version""",
            (season, day_from, day_to, version, actor),
        ).fetchone()
    else:
        for table in ("wild_stat_cohorts", "wild_stat_interests"):
            conn.execute(f"DELETE FROM {table} WHERE report_id=%s", (report["id"],))

    conn.execute(
        """UPDATE wild_stat_reports SET day_from=%s, day_to=%s, cohorts_total=%s,
               requested_sessions=%s, scheduled_sessions=%s, fulfillment=%s,
               recommendations=%s, computed_by=%s, computed_at=now()
           WHERE id=%s""",
        (
            day_from, day_to, totals["cohorts_total"], totals["requested_sessions"],
            totals["scheduled_sessions"], totals["fulfillment"], Jsonb(recommendations),
            actor, report["id"],
        ),
    )
    if rows:
        conn.cursor().executemany(
            """INSERT INTO wild_stat_cohorts(report_id,cohort_code,school,session_day,party_size,
                      requested_sessions,scheduled_sessions,shortfall,interest_tags,unmet_interests,
                      interest_shortfalls)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
            [
                (
                    report["id"], row["cohort_code"], row["school"], row["session_day"],
                    row["party_size"], row["requested_sessions"], row["scheduled_sessions"],
                    row["shortfall"], row["interest_tags"], row["unmet_interests"],
                    Jsonb(row["interest_shortfalls"]),
                )
                for row in rows
            ],
        )
    conn.cursor().executemany(
        """INSERT INTO wild_stat_interests(report_id,interest,groups_total,requested_sessions,
                  scheduled_sessions,gap_sessions)
           VALUES (%s,%s,%s,%s,%s,%s)""",
        [
            (
                report["id"], tag, stat["groups_total"], stat["requested_sessions"],
                stat["scheduled_sessions"], stat["gap_sessions"],
            )
            for tag, stat in interests.items()
        ],
    )
    return {"report_id": report["id"], "season": season, "version": report["version"],
            "state": "draft", **totals, "recommendations": recommendations}


def publish(conn, season, actor):
    """Swap the draft into the published slot atomically; a failure keeps the old version."""
    conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"wild-stats:{season}",))
    draft = conn.execute(
        "SELECT id, version FROM wild_stat_reports WHERE season=%s AND state='draft' FOR UPDATE",
        (season,),
    ).fetchone()
    if draft is None:
        raise DomainError(409, "没有可发布的统计草稿")
    conn.execute(
        "UPDATE wild_stat_reports SET state='superseded' WHERE season=%s AND state='published'",
        (season,),
    )
    return conn.execute(
        """UPDATE wild_stat_reports SET state='published', published_by=%s, published_at=now()
           WHERE id=%s RETURNING id, season, version, state, published_at""",
        (actor, draft["id"]),
    ).fetchone()


def _interest_rows(conn, report_id):
    return conn.execute(
        """SELECT interest,groups_total,requested_sessions,scheduled_sessions,gap_sessions
           FROM wild_stat_interests WHERE report_id=%s ORDER BY interest""",
        (report_id,),
    ).fetchall()


def _report_view(conn, report):
    if report is None:
        return None
    return {
        "report_id": report["id"], "season": report["season"], "state": report["state"],
        "version": report["version"],
        "window": {"day_from": report["day_from"], "day_to": report["day_to"]},
        "cohorts_total": report["cohorts_total"],
        "requested_sessions": report["requested_sessions"],
        "scheduled_sessions": report["scheduled_sessions"],
        "fulfillment": float(report["fulfillment"]) if report["fulfillment"] is not None else None,
        "computed_at": report["computed_at"], "published_at": report["published_at"],
        "interests": _interest_rows(conn, report["id"]),
        "recommendations": report["recommendations"],
    }


def _by_state(conn, season, state):
    return conn.execute(
        "SELECT * FROM wild_stat_reports WHERE season=%s AND state=%s",
        (season, state),
    ).fetchone()


def overview(conn, season):
    return {
        "season": season,
        "published": _report_view(conn, _by_state(conn, season, "published")),
        "draft": _report_view(conn, _by_state(conn, season, "draft")),
    }


def list_reports(conn):
    return conn.execute(
        """SELECT season,state,version,cohorts_total,requested_sessions,scheduled_sessions,
                  fulfillment,computed_at,published_at
           FROM wild_stat_reports ORDER BY season, version"""
    ).fetchall()


def _pick_report(conn, season, state):
    if state is not None:
        report = _by_state(conn, season, state)
        if report is None:
            raise DomainError(404, f"季度 {season} 没有{state}状态的统计")
        return report
    report = _by_state(conn, season, "published") or _by_state(conn, season, "draft")
    if report is None:
        raise DomainError(404, f"季度 {season} 尚未统计")
    return report


def cohort_rows(conn, season, state):
    report = _pick_report(conn, season, state)
    rows = conn.execute(
        """SELECT cohort_code,school,session_day,party_size,requested_sessions,scheduled_sessions,
                  shortfall,interest_tags,unmet_interests,interest_shortfalls
           FROM wild_stat_cohorts WHERE report_id=%s ORDER BY cohort_code LIMIT 500""",
        (report["id"],),
    ).fetchall()
    return {"season": season, "state": report["state"], "version": report["version"],
            "cohorts": rows}


def cohort_row(conn, season, code, state):
    report = _pick_report(conn, season, state)
    row = conn.execute(
        """SELECT cohort_code,school,session_day,party_size,requested_sessions,scheduled_sessions,
                  shortfall,interest_tags,unmet_interests,interest_shortfalls
           FROM wild_stat_cohorts WHERE report_id=%s AND cohort_code=%s""",
        (report["id"], code),
    ).fetchone()
    if row is None:
        raise DomainError(404, "该团体不在本季统计中")
    return {"season": season, "state": report["state"], "version": report["version"], **row}


def version_view(conn, season, version):
    report = conn.execute(
        "SELECT * FROM wild_stat_reports WHERE season=%s AND version=%s",
        (season, version),
    ).fetchone()
    if report is None:
        raise DomainError(404, "未找到该版本统计")
    return _report_view(conn, report)
