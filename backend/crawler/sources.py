"""Bounded, maintainable production discovery configuration."""

from __future__ import annotations

from dataclasses import dataclass
import json
from pathlib import Path
import time
from urllib.parse import urlencode


@dataclass(frozen=True)
class SourceSpec:
    provider: str
    url: str
    company: str | None = None
    board_identifier: str | None = None

    @property
    def key(self) -> str:
        return f"{self.provider}:{self.board_identifier or self.url}"


LINKEDIN_DFW_KEYWORDS = (
    "software engineering intern",
    "software developer intern",
    "computer science intern",
    "information technology intern",
    "data engineer intern",
    "data science intern",
    "cybersecurity intern",
    "cloud intern",
    "devops intern",
    "AI intern",
    "machine learning intern",
    "QA software test intern",
    "junior software engineer",
    "entry level software engineer",
    "entry level developer",
    "new grad software engineer",
)

LINKEDIN_REMOTE_KEYWORDS = (
    "software engineering intern",
    "software developer intern",
    "data engineer intern",
    "data science intern",
    "cybersecurity intern",
    "cloud devops intern",
    "AI machine learning intern",
    "entry level software engineer",
)

# Handshake publishes a fixed set of public search pages (internships/<geo>/<role>/,
# find-jobs/<geo>/<role>/, */role/<role>/ nationwide, and find-jobs/e/<employer>/).
# Only pages listed in its sitemap exist; any other combination is a 404 and each
# page is a fixed snapshot (15 cards, 50 on employer pages) with no pagination.
# Coverage therefore comes from crawling every relevant page. A live crawl reads the
# sitemap and keeps the pages matching these allowlists; HANDSHAKE_URLS is the
# fallback when the sitemap cannot be read.
HANDSHAKE_SITEMAP_URL = "https://joinhandshake.com/sitemap.xml"
# "internships" = internships; "find-jobs" = full-time and other non-internship jobs.
HANDSHAKE_FAMILIES = ("internships", "find-jobs")
# Geography slugs for the DFW feed. "role" is Handshake's nationwide page; its
# listings still pass the card location check, so only remote and DFW roles remain.
HANDSHAKE_GEOS = ("dallas-tx", "fort-worth-tx", "remote")
# Role pages that are technology or technology-adjacent. Handshake has no public
# keyword search: these category slugs are the only role pages it publishes (any
# other slug, e.g. "web-design" or "frontend", is a 404). Titles such as front end,
# back end, web design, or UX are found inside these categories and accepted by
# services/job_relevance.py. Every job still passes the relevance filter, and
# clearly unrelated titles are dropped from the search card without fetching the
# posting, so a broad category costs about one request.
HANDSHAKE_CORE_ROLE_SLUGS = (
    "computer-science",
    "software-engineering",
    "web-it",
    "information-technology",
    "cybersecurity",
    "ai-engineering",
    "data-science",
    "data-analytics",
    "qa-testing",
    "product-management",
    "project-management",
    "graphic-design",
    "art-design",
    "engineering",
    "electrical-engineering",
    "early-career-programs",
)
HANDSHAKE_ADJACENT_ROLE_SLUGS = (
    "aerospace-engineering",        # avionics, embedded, simulation
    "biomedical-engineering",       # medical devices, health tech
    "mechanical-engineering",       # robotics, controls, CAD
    "industrial-manufacturing-engineering",  # automation, MES, PLC
    "architecture",                 # CAD, BIM, visualization
    "photography",                  # digital media, video, 3D
    "marketing",                    # web, design, marketing analytics
    "writing-journalism",           # technical writing, content design
    "customer-success",             # SaaS support, solutions
    "business",                     # business technology / analyst roles
    "business-consulting",          # technology consulting programs
    "consulting",
    "operations",                   # IT and business systems operations
    "compliance",                   # security, IT risk, GRC
    "science-research",             # research programming, data
    "student-research",
)
HANDSHAKE_ROLE_SLUGS = HANDSHAKE_CORE_ROLE_SLUGS + HANDSHAKE_ADJACENT_ROLE_SLUGS
# Employer pages (find-jobs/e/<slug>/). "*" takes every employer page Handshake
# publishes: on these all-jobs pages a title must show a technology signal before
# its posting is fetched, and the location check keeps DFW and remote roles only.
HANDSHAKE_EMPLOYER_SLUGS = ("*",)
# Each run crawls the core pages first, then a rotating share of the rest so that
# every page is crawled across a day's runs even though one run cannot reach all.
HANDSHAKE_RUNS_PER_DAY = 4


def _handshake_page(path: str) -> str:
    return f"https://joinhandshake.com/{path}/"


# Every in-scope page in the Handshake sitemap on 2026-11-22, in crawl-tier order.
# Used only when the live sitemap cannot be read; scripts/validate_job_sources.py
# reports drift between this list and the sitemap.
HANDSHAKE_URLS = tuple(_handshake_page(path) for path in (
    "internships/dallas-tx/computer-science",
    "internships/dallas-tx/data-science",
    "internships/dallas-tx/engineering",
    "find-jobs/dallas-tx/early-career-programs",
    "find-jobs/dallas-tx/engineering",
    "find-jobs/dallas-tx/project-management",
    "find-jobs/dallas-tx/software-engineering",
    "find-jobs/dallas-tx/web-it",
    "find-jobs/fort-worth-tx/engineering",
    "internships/remote/computer-science",
    "internships/remote/data-science",
    "internships/remote/engineering",
    "internships/remote/graphic-design",
    "internships/remote/information-technology",
    "internships/remote/project-management",
    "find-jobs/remote/ai-engineering",
    "find-jobs/remote/cybersecurity",
    "find-jobs/remote/data-analytics",
    "find-jobs/remote/data-science",
    "find-jobs/remote/graphic-design",
    "find-jobs/remote/product-management",
    "find-jobs/remote/project-management",
    "find-jobs/remote/software-engineering",
    "find-jobs/remote/web-it",
    "internships/dallas-tx",
    "internships/remote",
    "find-jobs/dallas-tx",
    "find-jobs/fort-worth-tx",
    "find-jobs/remote",
    "internships/dallas-tx/marketing",
    "internships/remote/business",
    "internships/remote/consulting",
    "internships/remote/marketing",
    "find-jobs/dallas-tx/business-consulting",
    "find-jobs/dallas-tx/customer-success",
    "find-jobs/dallas-tx/marketing",
    "find-jobs/dallas-tx/operations",
    "find-jobs/fort-worth-tx/customer-success",
    "find-jobs/fort-worth-tx/marketing",
    "find-jobs/remote/business-consulting",
    "find-jobs/remote/compliance",
    "find-jobs/remote/customer-success",
    "find-jobs/remote/marketing",
    "find-jobs/remote/operations",
    "find-jobs/e/aaa",
    "find-jobs/e/abbott",
    "find-jobs/e/aflac",
    "find-jobs/e/allied-universal",
    "find-jobs/e/amazon",
    "find-jobs/e/applied-materials",
    "find-jobs/e/aramark",
    "find-jobs/e/ascension",
    "find-jobs/e/att",
    "find-jobs/e/avis",
    "find-jobs/e/boston-university",
    "find-jobs/e/bright-horizons",
    "find-jobs/e/caci",
    "find-jobs/e/canon",
    "find-jobs/e/cemex",
    "find-jobs/e/christus-health",
    "find-jobs/e/cleveland-clinic",
    "find-jobs/e/cvs",
    "find-jobs/e/dollar-tree",
    "find-jobs/e/dominos",
    "find-jobs/e/duke-health",
    "find-jobs/e/equinox",
    "find-jobs/e/fedex",
    "find-jobs/e/five-below",
    "find-jobs/e/gamestop",
    "find-jobs/e/harbor-freight",
    "find-jobs/e/hertz",
    "find-jobs/e/honeywell",
    "find-jobs/e/hp",
    "find-jobs/e/hpe",
    "find-jobs/e/jpmorganchase",
    "find-jobs/e/kindercare",
    "find-jobs/e/kohls",
    "find-jobs/e/kroger",
    "find-jobs/e/l3harris",
    "find-jobs/e/live-nation",
    "find-jobs/e/lowes",
    "find-jobs/e/macys",
    "find-jobs/e/marcus-millichap",
    "find-jobs/e/mayo-clinic",
    "find-jobs/e/medtronic",
    "find-jobs/e/michaels",
    "find-jobs/e/nordstrom",
    "find-jobs/e/northrop-grumman",
    "find-jobs/e/nyu-langone",
    "find-jobs/e/salvation-army",
    "find-jobs/e/scheels",
    "find-jobs/e/sephora",
    "find-jobs/e/skechers",
    "find-jobs/e/spacex",
    "find-jobs/e/state-farm",
    "find-jobs/e/stryker",
    "find-jobs/e/t-mobile",
    "find-jobs/e/tapestry",
    "find-jobs/e/texas-instruments",
    "find-jobs/e/tiktok",
    "find-jobs/e/total-wine",
    "find-jobs/e/trane",
    "find-jobs/e/under-armour",
    "find-jobs/e/urbn",
    "find-jobs/e/varsity-tutors",
    "find-jobs/e/verizon",
    "find-jobs/e/walmart",
    "find-jobs/e/ymca",
    "internships/role/ai-engineering",
    "internships/role/computer-science",
    "internships/role/cybersecurity",
    "internships/role/data-science",
    "internships/role/electrical-engineering",
    "internships/role/engineering",
    "internships/role/graphic-design",
    "internships/role/information-technology",
    "internships/role/project-management",
    "find-jobs/role/ai-engineering",
    "find-jobs/role/art-design",
    "find-jobs/role/cybersecurity",
    "find-jobs/role/data-analytics",
    "find-jobs/role/data-science",
    "find-jobs/role/early-career-programs",
    "find-jobs/role/electrical-engineering",
    "find-jobs/role/engineering",
    "find-jobs/role/graphic-design",
    "find-jobs/role/product-management",
    "find-jobs/role/project-management",
    "find-jobs/role/qa-testing",
    "find-jobs/role/software-engineering",
    "find-jobs/role/web-it",
    "internships/role/aerospace-engineering",
    "internships/role/architecture",
    "internships/role/business",
    "internships/role/consulting",
    "internships/role/industrial-manufacturing-engineering",
    "internships/role/marketing",
    "internships/role/mechanical-engineering",
    "internships/role/writing-journalism",
    "find-jobs/role/aerospace-engineering",
    "find-jobs/role/biomedical-engineering",
    "find-jobs/role/business-consulting",
    "find-jobs/role/compliance",
    "find-jobs/role/customer-success",
    "find-jobs/role/industrial-manufacturing-engineering",
    "find-jobs/role/marketing",
    "find-jobs/role/mechanical-engineering",
    "find-jobs/role/operations",
    "find-jobs/role/photography",
    "find-jobs/role/science-research",
    "find-jobs/role/student-research",
    "find-jobs/role/writing-journalism",
))

# A search gets a modest share of the run so the first broad query cannot starve
# later specialties. Source ceilings bound scheduled request volume.
PER_SEARCH_ACCEPT_LIMIT = 20
PER_SEARCH_TIME_LIMIT_SEC = 2 * 60
# The workflow runs LinkedIn, Handshake, and direct ATS feeds with a 45-minute cap.
# These hard source budgets leave at least ten minutes for setup and migrations.
DEFAULT_SOURCE_TIME_LIMITS_SEC = {
    "linkedin": 16 * 60,
    "handshake": 13 * 60,
    "ats": 6 * 60,
    "adzuna": 2 * 60,
    "usajobs": 2 * 60,
    "all": 32 * 60,
}
DEFAULT_SOURCE_LIMITS = {"linkedin": 150, "handshake": 200, "ats": 100,
                         "adzuna": 50, "usajobs": 50, "all": 300}


def _linkedin_url(keywords: str, location: str, *, remote: bool = False) -> str:
    params = {"keywords": keywords, "location": location, "f_E": "1,2"}
    if remote:
        params["f_WT"] = "2"
    return "https://www.linkedin.com/jobs/search/?" + urlencode(params)


LINKEDIN_URLS = tuple(
    _linkedin_url(keyword, "Dallas-Fort Worth Metroplex")
    for keyword in LINKEDIN_DFW_KEYWORDS
) + tuple(
    _linkedin_url(keyword, "United States", remote=True)
    for keyword in LINKEDIN_REMOTE_KEYWORDS
)

# Public, unauthenticated company-operated ATS feeds. Each feed is one bounded
# request and every returned posting still passes HireSense's normal relevance,
# experience, geography, identity, deduplication, and lifecycle pipeline.
ATS_REGISTRY = Path(__file__).with_name("ats_registry.json")
ATS_URLS = {
    "greenhouse": "https://boards-api.greenhouse.io/v1/boards/{board}/jobs?content=true",
    "lever": "https://api.lever.co/v0/postings/{board}?mode=json",
    "ashby": "https://api.ashbyhq.com/posting-api/job-board/{board}?includeCompensation=true",
}


def ats_sources(path: Path = ATS_REGISTRY) -> list[SourceSpec]:
    """Load validated company boards without editing crawler code."""
    rows = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(rows, list):
        raise ValueError("ATS registry must be a list")
    specs = []
    seen = set()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("ATS registry entries must be objects")
        if not isinstance(row.get("enabled"), bool):
            raise ValueError("ATS enabled must be boolean")
        if not row["enabled"]:
            continue
        provider = row.get("provider")
        company = row.get("company")
        board = row.get("board_identifier")
        if provider not in ATS_URLS or not isinstance(company, str) or not company.strip():
            raise ValueError("Invalid ATS provider or company")
        if not isinstance(board, str) or not board or not all(c.isalnum() or c in "-_" for c in board):
            raise ValueError("Invalid ATS board identifier")
        key = (provider, board.casefold())
        if key in seen:
            raise ValueError("Duplicate ATS board")
        seen.add(key)
        specs.append(SourceSpec(provider, ATS_URLS[provider].format(board=board), company.strip(), board))
    return specs


# Compatibility snapshot for legacy config checks; live crawls load the file anew.
DIRECT_ATS_SOURCES = tuple(ats_sources())


def _handshake_run_slot(now: float | None = None) -> int:
    """Which of the day's runs this is (0..HANDSHAKE_RUNS_PER_DAY-1), from the UTC clock."""
    seconds_per_slot = 24 * 3600 / HANDSHAKE_RUNS_PER_DAY
    return int((time.time() if now is None else now) // seconds_per_slot) % HANDSHAKE_RUNS_PER_DAY


def rotate_handshake_urls(urls, slot: int) -> tuple[str, ...]:
    """Core pages first, then the remaining pages starting at this run's share of them."""
    from crawler.parsers.handshake import CORE_TIER_MAX, search_url_tier

    def tier(url):
        value = search_url_tier(url, geos=HANDSHAKE_GEOS, roles=HANDSHAKE_ROLE_SLUGS,
                                employers=HANDSHAKE_EMPLOYER_SLUGS, core_roles=HANDSHAKE_CORE_ROLE_SLUGS)
        return 99 if value is None else value

    core = [url for url in urls if tier(url) <= CORE_TIER_MAX]
    rest = [url for url in urls if tier(url) > CORE_TIER_MAX]
    offset = (len(rest) * (slot % HANDSHAKE_RUNS_PER_DAY)) // HANDSHAKE_RUNS_PER_DAY
    return tuple(core + rest[offset:] + rest[:offset])


def handshake_search_urls(*, discover: bool = False, now: float | None = None) -> tuple[str, ...]:
    """Handshake starting pages for this run.

    With ``discover`` the pages come live from the sitemap (falling back to the
    built-in list) and the non-core pages are rotated so each run starts at a
    different quarter of them. Without it, the built-in list is returned as is.
    """
    if not discover:
        return HANDSHAKE_URLS
    from crawler.parsers.handshake import discover_search_urls

    urls = discover_search_urls(
        HANDSHAKE_SITEMAP_URL,
        families=HANDSHAKE_FAMILIES,
        geos=HANDSHAKE_GEOS,
        roles=HANDSHAKE_ROLE_SLUGS,
        employers=HANDSHAKE_EMPLOYER_SLUGS,
        core_roles=HANDSHAKE_CORE_ROLE_SLUGS,
    )
    if not urls:
        print("[handshake] sitemap discovery failed; using the built-in page list", flush=True)
        urls = HANDSHAKE_URLS
    return rotate_handshake_urls(urls, _handshake_run_slot(now))


def source_specs(source: str, *, discover: bool = False) -> list[SourceSpec]:
    """Starting points for a crawl. ``discover`` allows network discovery (live crawls only)."""
    urls: list[SourceSpec] = []
    # In a combined run, collect Handshake's smaller fixed public grids first;
    # otherwise LinkedIn can consume the entire combined ceiling by itself.
    if source in {"all", "handshake"}:
        urls.extend(SourceSpec("handshake", url) for url in handshake_search_urls(discover=discover))
    if source in {"all", "linkedin"}:
        urls.extend(SourceSpec("linkedin", url) for url in LINKEDIN_URLS)
    if source in {"all", "ats"}:
        urls.extend(ats_sources())
    if source in {"all", "adzuna"}:
        urls.append(SourceSpec("adzuna", "official-api", "Adzuna", "dfw-early-career"))
    if source in {"all", "usajobs"}:
        urls.append(SourceSpec("usajobs", "official-api", "USAJOBS", "dfw-tech"))
    return urls


def source_urls(source: str) -> list[tuple[str, str]]:
    """Compatibility view used by existing callers and configuration tests."""
    return [(spec.provider, spec.url) for spec in source_specs(source)]
