import os

os.environ.setdefault("DATABASE_URL", "postgresql://wangxu@127.0.0.1:15432/wangxu")
os.environ.setdefault("REDIS_URL", "redis://127.0.0.1:6379/0")
os.environ.setdefault("PROJECT_ID", "wangxu-0095-test")
os.environ.setdefault("JWT_SECRET", "test-secret-key-with-at-least-32-chars!")

import pytest

from core.bootstrap import migrate
from core.db import transaction

DOMAIN_TABLES = (
    "wild_stat_cohorts", "wild_stat_interests", "wild_stat_reports",
    "wild_reservations", "wild_plan_slots", "wild_plans", "wild_cohorts",
    "wild_slots", "wild_lessons",
)


@pytest.fixture(scope="session", autouse=True)
def schema():
    migrate()
    with transaction() as conn:
        for uid, role in ((1, "admin"), (2, "operator"), (3, "viewer")):
            conn.execute(
                "INSERT INTO users(id,username,password,role) OVERRIDING SYSTEM VALUE"
                " VALUES (%s,%s,'x',%s) ON CONFLICT (id) DO NOTHING",
                (uid, f"user{uid}", role),
            )


@pytest.fixture()
def conn():
    with transaction() as session:
        session.execute(f"TRUNCATE {', '.join(DOMAIN_TABLES)} CASCADE")
        yield session
