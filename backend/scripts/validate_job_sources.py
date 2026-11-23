"""Run live source discovery without importing database connection code."""

from __future__ import annotations

import argparse
import time

from crawler.parsers.handshake import parse_job_handshake, reset_seen_jobs
from crawler.parsers.linkedin import parse_job_linkedin
from crawler.sources import (
    DEFAULT_SOURCE_LIMITS, HANDSHAKE_URLS, PER_SEARCH_ACCEPT_LIMIT, handshake_search_urls, source_specs,
)
from database.job_identity import build_job_identity


def report_handshake_drift() -> None:
    """Compare the live sitemap's in-scope pages with the built-in fallback list."""
    live = set(handshake_search_urls(discover=True))
    snapshot = set(HANDSHAKE_URLS)
    if live == snapshot:
        print(f"[validate] handshake fallback list matches the sitemap ({len(live)} pages)", flush=True)
        return
    for url in sorted(snapshot - live):
        print(f"[validate] handshake page gone from sitemap (remove from HANDSHAKE_URLS): {url}", flush=True)
    for url in sorted(live - snapshot):
        print(f"[validate] new in-scope handshake page (add to HANDSHAKE_URLS): {url}", flush=True)


def validate(source: str, limit: int) -> dict:
    started = time.monotonic()
    unique_jobs: list[dict] = []
    seen: set[str] = set()
    result = {"discovered": 0, "accepted": 0, "rejected": 0, "duplicates": 0, "source_errors": 0}
    if source in {"all", "handshake"}:
        report_handshake_drift()
    reset_seen_jobs()
    urls = [(spec.provider, spec.url) for spec in source_specs(source, discover=True)
            if spec.provider in {"linkedin", "handshake"}]
    for index, (source_name, url) in enumerate(urls, start=1):
        if len(unique_jobs) >= limit:
            break
        stats: dict[str, int] = {}
        per_search = min(PER_SEARCH_ACCEPT_LIMIT, limit - len(unique_jobs))
        print(f"[validate] {source_name} search {index}/{len(urls)} limit={per_search}: {url}", flush=True)
        try:
            parser = parse_job_linkedin if source_name == "linkedin" else parse_job_handshake
            jobs = parser(url, max_jobs=per_search, time_limit_sec=600, stats=stats)
        except Exception as exc:
            result["source_errors"] += 1
            print(f"[validate] source failure: {exc}", flush=True)
            continue
        result["discovered"] += stats.get("discovered", len(jobs))
        result["accepted"] += len(jobs)
        result["rejected"] += stats.get("skipped", 0)
        result["source_errors"] += stats.get("errors", 0)
        if stats.get("error_code"):
            print(f"[validate] source error_code={stats['error_code']}", flush=True)
        for job in jobs:
            identity = build_job_identity(job)
            keys = set()
            if identity:
                keys.add(identity.identity_key)
                if identity.canonical_url:
                    keys.add(f"url:{identity.canonical_url}")
            if keys & seen:
                result["duplicates"] += 1
                continue
            seen.update(keys)
            unique_jobs.append(job)
            if len(unique_jobs) >= limit:
                break

    result["unique"] = len(unique_jobs)
    result["duration_seconds"] = round(time.monotonic() - started, 1)
    print("[validate] accepted sample:", flush=True)
    for job in unique_jobs[:10]:
        print(f"  - {job.get('job_title')} — {job.get('company')}", flush=True)
    print(
        "[validate] summary " + " ".join(f"{key}={value}" for key, value in result.items()),
        flush=True,
    )
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", choices=("all", "linkedin", "handshake"), default="all")
    parser.add_argument("--limit", type=int)
    args = parser.parse_args()
    limit = args.limit or DEFAULT_SOURCE_LIMITS[args.source]
    if limit < 1:
        parser.error("--limit must be at least 1")
    validate(args.source, limit)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
