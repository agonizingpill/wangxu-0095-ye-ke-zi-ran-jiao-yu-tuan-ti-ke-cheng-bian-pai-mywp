"""Season demand-gap statistics: compute drafts, publish snapshots, drill into cohorts."""

from typing import Literal

from fastapi import APIRouter, Depends, Path

from core.access import allow
from core.db import transaction
from domain import stats
from domain.contracts import StatsCompute

router = APIRouter(prefix="/stats/demand-gap", tags=["Demand gap statistics"])
SEASON = Path(pattern=r"^\d{4}-Q[1-4]$")


@router.get("")
def all_reports(_user=Depends(allow())):
    with transaction() as conn:
        return {"reports": stats.list_reports(conn)}


@router.post("/compute")
def compute_report(data: StatsCompute, user=Depends(allow("operator", "admin"))):
    with transaction() as conn:
        return stats.compute(conn, data.season, data.day_from, data.day_to, user["id"])


@router.post("/{season}/publish")
def publish_report(season: str = SEASON, user=Depends(allow("admin"))):
    with transaction() as conn:
        return stats.publish(conn, season, user["id"])


@router.get("/{season}")
def season_overview(season: str = SEASON, _user=Depends(allow())):
    with transaction() as conn:
        return stats.overview(conn, season)


@router.get("/{season}/cohorts")
def season_cohorts(
    season: str = SEASON,
    state: Literal["draft", "published"] | None = None,
    _user=Depends(allow()),
):
    with transaction() as conn:
        return stats.cohort_rows(conn, season, state)


@router.get("/{season}/cohorts/{code}")
def season_cohort(
    code: str,
    season: str = SEASON,
    state: Literal["draft", "published"] | None = None,
    _user=Depends(allow()),
):
    with transaction() as conn:
        return stats.cohort_row(conn, season, code, state)


@router.get("/{season}/reports/{version}")
def season_version(season: str = SEASON, version: int = Path(ge=1), _user=Depends(allow())):
    with transaction() as conn:
        return stats.version_view(conn, season, version)
