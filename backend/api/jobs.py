from collections import Counter
import logging
import os
import threading
import time
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query

try:
    from backend.database.queries import (
        fetch_all_jobs_from_db,
        fetch_job_by_id_from_db,
    )
except ImportError:
    try:
        from database.queries import (
            fetch_all_jobs_from_db,
            fetch_job_by_id_from_db,
        )
    except ImportError:
        fetch_all_jobs_from_db = None
        fetch_job_by_id_from_db = None

try:
    from services.job_listing import assemble_job_page
    from services.job_location import market_area_label
except ImportError:
    from backend.services.job_listing import assemble_job_page
    from backend.services.job_location import market_area_label

router = APIRouter(prefix="/jobs", tags=["jobs"])
logger = logging.getLogger(__name__)
_CATALOG_TTL_SECONDS = max(1, int(os.getenv("JOB_CATALOG_CACHE_SECONDS", "15")))
_MARKET_TTL_SECONDS = max(1, int(os.getenv("MARKET_INSIGHTS_CACHE_SECONDS", "60")))
_catalog_cache: dict[str, tuple[float, object, list[dict]]] = {}
_catalog_cache_lock = threading.Lock()
_market_cache: tuple[float, object, dict] | None = None
_market_cache_lock = threading.Lock()


def get_jobs_data(geo: str = "dfw"):
    if fetch_all_jobs_from_db is None:
        logger.error("Jobs database query module is unavailable")
        raise HTTPException(status_code=503, detail="Job service temporarily unavailable")
    now = time.monotonic()
    cached = _catalog_cache.get(geo)
    if cached and cached[0] > now and cached[1] is fetch_all_jobs_from_db:
        return cached[2]
    try:
        with _catalog_cache_lock:
            cached = _catalog_cache.get(geo)
            if cached and cached[0] > time.monotonic() and cached[1] is fetch_all_jobs_from_db:
                return cached[2]
            jobs = fetch_all_jobs_from_db(scope=geo)
            _catalog_cache[geo] = (time.monotonic() + _CATALOG_TTL_SECONDS, fetch_all_jobs_from_db, jobs)
            return jobs
    except Exception:
        logger.exception("Failed to read jobs from the database")
        raise HTTPException(status_code=503, detail="Job service temporarily unavailable")


@router.get("/market-insights")
def get_market_insights():
    global _market_cache
    cached = _market_cache
    if cached and cached[0] > time.monotonic() and cached[1] is fetch_all_jobs_from_db:
        return cached[2]

    jobs = get_jobs_data()

    skill_counter = Counter()
    location_counter = Counter()
    company_counter = Counter()

    for job in jobs:
        for tag in job.get("tags", []):
            skill_counter[tag] += 1

        # Count by a normalized area so "Dallas" and "dallas, texas" are one row,
        # and regional/unclear DFW postings show as "Dallas-Fort Worth area".
        area = market_area_label(job.get("location"), job.get("hybrid"))
        if area:
            location_counter[area] += 1

        company = job.get("company", "Unknown")
        company_counter[company] += 1

    total_jobs = len(jobs)
    remote_jobs = sum(1 for job in jobs if job.get("hybrid") == "Remote")
    hybrid_jobs = sum(1 for job in jobs if job.get("hybrid") == "Hybrid")
    onsite_jobs = sum(1 for job in jobs if job.get("hybrid") == "On-site")

    result = {
        "overview": {
            "total_jobs": total_jobs,
            "remote_jobs": remote_jobs,
            "hybrid_jobs": hybrid_jobs,
            "onsite_jobs": onsite_jobs,
        },
        "trending_skills": [
            {"name": name, "count": count}
            for name, count in skill_counter.most_common(6)
        ],
        "top_locations": [
            {"city": city, "count": count}
            for city, count in location_counter.most_common(5)
        ],
        "top_companies": [
            {"name": name, "count": count}
            for name, count in company_counter.most_common(5)
        ],
    }
    with _market_cache_lock:
        _market_cache = (time.monotonic() + _MARKET_TTL_SECONDS, fetch_all_jobs_from_db, result)
    return result


def _query_values(values: list[str] | None) -> list[str]:
    return [value.strip() for value in (values or []) if value and value.strip()]


@router.get("/")
def get_jobs(
    page: Annotated[int, Query(ge=1)] = 1,
    page_size: Annotated[int, Query(ge=1, le=50)] = 20,
    q: str = "",
    city: Annotated[list[str] | None, Query()] = None,
    style: Annotated[list[str] | None, Query()] = None,
    experience: Annotated[list[str] | None, Query()] = None,
    salary: Annotated[list[str] | None, Query()] = None,
    job_type: Annotated[list[str] | None, Query(alias="type")] = None,
    date: Annotated[list[str] | None, Query()] = None,
    skill: Annotated[list[str] | None, Query()] = None,
    source: Annotated[list[str] | None, Query()] = None,
    sort: str = "recently-discovered",
    geo: Annotated[str, Query(pattern="^(dfw|remote|texas|nationwide)$")] = "dfw",
):
    catalog = get_jobs_data("nationwide" if geo == "remote" else geo)
    if geo == "remote":
        catalog = [job for job in catalog if job.get("hybrid") == "Remote"]
    return assemble_job_page(
        catalog,
        page=page,
        page_size=page_size,
        q=q,
        cities=_query_values(city),
        styles=_query_values(style),
        experience=_query_values(experience),
        salaries=_query_values(salary),
        job_types=_query_values(job_type),
        dates=_query_values(date),
        skills=_query_values(skill),
        sources=_query_values(source),
        sort=sort,
    )


@router.get("/{job_id}")
def get_job_by_id(job_id: int):
    if fetch_job_by_id_from_db is None:
        logger.error("Jobs database query module is unavailable")
        raise HTTPException(status_code=503, detail="Job service temporarily unavailable")
    try:
        job = fetch_job_by_id_from_db(job_id)
    except Exception:
        logger.exception("Failed to read job id=%s from the database", job_id)
        raise HTTPException(status_code=503, detail="Job service temporarily unavailable")
    if job:
        return job

    raise HTTPException(status_code=404, detail="Job not found")
