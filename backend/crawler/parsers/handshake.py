"""Handshake public job pages: discovery, search-grid parsing, and posting details.

Handshake publishes logged-out search pages (internships/..., find-jobs/...) as a
fixed snapshot of job cards with no pagination, plus one public page per job that
carries a schema.org JobPosting. Coverage comes from crawling many search pages
(see crawler/sources.py); every failure mode is reported with an error code so a
blocked or changed site cannot look like a quiet, successful crawl.
"""

import json
import re
import time
from datetime import datetime, timezone
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup

from crawler.parsers.description import html_to_structured_text
from services.job_relevance import assess_job_relevance
from services.job_experience import assess_job_experience
from services.job_location import assess_job_geography, assess_job_location
from services.job_pay import (
    DAILY, FULL_YEAR, HOURLY, MONTHLY, WEEKLY, YEARLY,
    internship_pay_period, pay_for_period,
)

try:
    from crawler.parsers.linkedin import (
        JOB_DETAIL_DELAY_SEC,
        _extract_external_url_from_description,
        _extract_salary_from_description,
        _get_with_retries,
        _hourly_rate_pair_hint,
        _normalize_linkedin_text,
        _parse_salary_number,
        _salary_period_multiplier,
        _sleep,
        _time_up,
    )
except ImportError:
    try:
        from parsers.linkedin import (
            JOB_DETAIL_DELAY_SEC,
            _extract_external_url_from_description,
            _extract_salary_from_description,
            _get_with_retries,
            _hourly_rate_pair_hint,
            _normalize_linkedin_text,
            _parse_salary_number,
            _salary_period_multiplier,
            _sleep,
            _time_up,
        )
    except ImportError:
        from backend.crawler.parsers.linkedin import (
            JOB_DETAIL_DELAY_SEC,
            _extract_external_url_from_description,
            _extract_salary_from_description,
            _get_with_retries,
            _hourly_rate_pair_hint,
            _normalize_linkedin_text,
            _parse_salary_number,
            _salary_period_multiplier,
            _sleep,
            _time_up,
        )


PUBLIC_BASE = "https://joinhandshake.com"
APP_BASE = "https://app.joinhandshake.com"
TARGET_EXPERIENCE_LEVELS = {"Internship", "Entry level"}
# Public search pages render a fixed card grid (15 cards, 50 on employer pages);
# `?page=` is ignored and "see all" requires a Handshake login.
SEARCH_RESULTS_PAGE_SIZE = 15
# Stop a search after this many detail pages in a row are refused (403, 429, 5xx,
# challenge page): continuing would only add load to a source that is blocking us.
CONSECUTIVE_BLOCK_LIMIT = 3
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
    "Referer": f"{PUBLIC_BASE}/find-jobs/",
}
_PUBLIC_JOB_ID_RE = re.compile(
    r"(?:app\.)?joinhandshake\.com/public/jobs/(\d+)",
    re.IGNORECASE,
)
_SENIOR_TITLE_RE = re.compile(
    r"\b(senior|sr\.?|staff|principal|director|vp|vice[ -]?president|"
    r"head of|chief|architect|manager)\b",
    re.IGNORECASE,
)
# Bot-protection / interstitial pages served with HTTP 200.
_CHALLENGE_RE = re.compile(
    r"captcha|cf-chl|challenge-platform|just a moment\.\.\.|attention required|"
    r"access denied|request unsuccessful|unusual traffic",
    re.IGNORECASE,
)
_SITEMAP_LOC_RE = re.compile(r"<loc>\s*([^<\s]+)\s*</loc>", re.IGNORECASE)
_EMPLOYMENT_TYPE_MAP = {
    "FULL_TIME": "Full-time",
    "FULLTIME": "Full-time",
    "PART_TIME": "Part-time",
    "PARTTIME": "Part-time",
    "CONTRACTOR": "Contract",
    "CONTRACT": "Contract",
    "TEMPORARY": "Temporary",
    "INTERN": "Internship",
    "INTERNSHIP": "Internship",
    "VOLUNTEER": "Volunteer",
    "PER_DIEM": "Per diem",
}
# When a posting lists several types, the most career-defining one names the job.
_EMPLOYMENT_TYPE_PRIORITY = ("INTERN", "INTERNSHIP", "FULL_TIME", "FULLTIME", "CONTRACTOR",
                             "CONTRACT", "TEMPORARY", "PART_TIME", "PARTTIME", "PER_DIEM", "VOLUNTEER")

# Job ids already handled in this process. The same posting appears on several
# search pages (city, role, employer); its detail page is fetched once per run.
_SEEN_JOB_IDS: set[str] = set()


def reset_seen_jobs():
    """Forget the job ids handled so far (a new crawl run, or tests)."""
    _SEEN_JOB_IDS.clear()


def _normalize_text(text):
    return _normalize_linkedin_text(text)


def _html_to_text(html):
    return _normalize_text(html_to_structured_text(html))


def _as_list(value):
    if value is None:
        return []
    if isinstance(value, list):
        return value
    return [value]


def _clean_job_title(title):
    if not title:
        return None
    parts = [part.strip() for part in str(title).split("|") if part.strip()]
    if len(parts) >= 2 and parts[-1].lower() == "handshake":
        parts = parts[:-1]
        if len(parts) >= 2:
            return parts[0]
    return parts[0] if parts else str(title).strip()


def _job_id_from_url(url):
    if not url:
        return None
    match = _PUBLIC_JOB_ID_RE.search(url)
    return match.group(1) if match else None


def _public_job_url(job_id):
    return f"{APP_BASE}/public/jobs/{job_id}"


def _looks_like_challenge(html):
    return bool(_CHALLENGE_RE.search((html or "")[:20000]))


# --------------------------------------------------------------------------
# Discovery: which search pages exist
# --------------------------------------------------------------------------

def _search_page_parts(url):
    parsed = urlparse(url)
    if not parsed.netloc.lower().endswith("joinhandshake.com") or parsed.netloc.lower().startswith("app."):
        return None
    return [part for part in parsed.path.split("/") if part]


# Tiers up to this one are crawled first on every run; later tiers rotate.
CORE_TIER_MAX = 2


def _search_page_tier(parts, geos, roles, employers, core_roles):
    """Crawl priority for a search page, or None when it is out of scope.

    Core (every run): 0 = DFW core technology roles, 1 = remote core roles,
    2 = all jobs in a target geography. Rotating: 3 = DFW/remote adjacent roles,
    4 = employer pages, 5 = nationwide core roles, 6 = nationwide adjacent roles
    (nationwide and employer listings survive only if remote or in DFW).
    """
    if not parts or parts[0] not in ("internships", "find-jobs"):
        return None
    if len(parts) == 2 and parts[1] in geos:
        return 2
    if len(parts) == 3 and parts[1] == "e":
        return 4 if ("*" in employers or parts[2] in employers) else None
    if len(parts) == 3 and parts[2] in roles:
        core = parts[2] in core_roles
        if parts[1] == "role":
            return 5 if core else 6
        if parts[1] in geos:
            if not core:
                return 3
            return 1 if parts[1] == "remote" else 0
    return None


def search_url_tier(url, *, geos, roles, employers, core_roles=None):
    """Crawl tier of a search page URL (see _search_page_tier), or None if out of scope."""
    parts = _search_page_parts(url)
    return _search_page_tier(parts, set(geos), set(roles), set(employers),
                             set(roles if core_roles is None else core_roles))


def select_search_urls(urls, *, families, geos, roles, employers, core_roles=None):
    """Keep in-scope search pages, ordered by crawl tier (internships first within a tier)."""
    selected = {}
    for url in urls:
        parts = _search_page_parts(url)
        if not parts or parts[0] not in families:
            continue
        tier = search_url_tier(url, geos=geos, roles=roles, employers=employers, core_roles=core_roles)
        if tier is None:
            continue
        canonical = f"{PUBLIC_BASE}/{'/'.join(parts)}/"
        selected[canonical] = (tier, families.index(parts[0]), canonical)
    return [entry[2] for entry in sorted(selected.values())]


def discover_search_urls(sitemap_url, *, families, geos, roles, employers, core_roles=None,
                         session=None, timeout=20):
    """Read Handshake's sitemap and return the in-scope search pages, or None on failure.

    The sitemap is the authoritative list: Handshake serves a 404 for any search
    page it does not list, so this keeps the crawl in step as pages are added or retired.
    """
    http = session or requests.Session()
    try:
        http.headers.update(HEADERS)
        response = http.get(sitemap_url, timeout=timeout)
        if response.status_code != 200:
            print(f"[handshake] sitemap index HTTP {response.status_code}", flush=True)
            return None
        locs = _SITEMAP_LOC_RE.findall(response.text)
        children = [loc for loc in locs if loc.lower().endswith(".xml")]
        pages = [loc for loc in locs if not loc.lower().endswith(".xml")]
        for child in children:
            if "public-jobs" in child or "profiles" in child:
                continue  # Job and profile sitemaps hold postings, not search pages.
            child_response = http.get(child, timeout=timeout)
            if child_response.status_code != 200:
                print(f"[handshake] sitemap part HTTP {child_response.status_code}", flush=True)
                return None
            pages.extend(_SITEMAP_LOC_RE.findall(child_response.text))
    except requests.RequestException as exc:
        print(f"[handshake] sitemap request failed: {type(exc).__name__}", flush=True)
        return None
    finally:
        if session is None:
            http.close()
    urls = select_search_urls(pages, families=families, geos=geos, roles=roles,
                              employers=employers, core_roles=core_roles)
    print(f"[handshake] sitemap lists {len(urls)} in-scope search pages", flush=True)
    return urls or None


# --------------------------------------------------------------------------
# Search pages
# --------------------------------------------------------------------------

def _parse_next_data(html):
    if not html:
        return None
    match = re.search(
        r'<script id="__NEXT_DATA__" type="application/json"[^>]*>(.*?)</script>',
        html,
        flags=re.DOTALL,
    )
    if not match:
        return None
    try:
        return json.loads(match.group(1))
    except json.JSONDecodeError:
        return None


def _parse_jobposting_ld(html):
    if not html:
        return None
    soup = BeautifulSoup(html, "html.parser")
    for script in soup.select('script[type="application/ld+json"]'):
        raw = script.string or script.get_text()
        if not raw:
            continue
        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            continue
        for node in _as_list(payload) + _as_list(
            payload.get("@graph") if isinstance(payload, dict) else None
        ):
            if isinstance(node, dict) and node.get("@type") == "JobPosting":
                return node
    return None


def _page_cards(page_props):
    """(cards, has_role_filter) for a role/city page or an employer page; (None, False) if unknown."""
    if isinstance(page_props.get("jobs"), list):
        return page_props["jobs"], bool(page_props.get("jobCategoryIds"))
    employer = page_props.get("employerJobsPageData")
    if isinstance(employer, dict) and isinstance(employer.get("jobs"), list):
        return employer["jobs"], False
    return None, False


def _extract_search_page(search_html):
    """Parse a search page into (listings, info).

    info["structure"] is "cards" (normal), "links" (card data missing; only job
    links found), or "unknown". info["role_filtered"] is False for pages that list
    every kind of job (a city's all-jobs page or an employer page).
    """
    next_data = _parse_next_data(search_html)
    page_props = ((next_data or {}).get("props") or {}).get("pageProps") or {}
    search_location = page_props.get("location") or {}
    cards, role_filtered = _page_cards(page_props)

    if cards is not None:
        listings = []
        for card in cards:
            if not isinstance(card, dict):
                continue
            job_id = _job_id_from_url(card.get("publicUrl"))
            if job_id:
                listings.append({"job_id": job_id, "card": card, "search_location": search_location})
        if listings or not cards:
            return listings, {"structure": "cards", "role_filtered": role_filtered}

    soup = BeautifulSoup(search_html or "", "html.parser")
    seen = set()
    listings = []
    for anchor in soup.select('a[href*="/public/jobs/"]'):
        job_id = _job_id_from_url(anchor.get("href", ""))
        if not job_id or job_id in seen:
            continue
        seen.add(job_id)
        listings.append({"job_id": job_id, "card": {}, "search_location": search_location})
    return listings, {"structure": "links" if listings else "unknown", "role_filtered": False}


def _extract_search_jobs(search_html):
    """Listings on a search page (compatibility helper)."""
    return _extract_search_page(search_html)[0]


def _location_part(value):
    if isinstance(value, dict):
        value = value.get("name") or value.get("value")
    return " ".join(str(value or "").split())


def _format_location(location):
    if not isinstance(location, dict):
        return None
    city = _location_part(
        location.get("city") or location.get("addressLocality")
    )
    region = _location_part(
        location.get("state")
        or location.get("stateName")
        or location.get("region")
        or location.get("addressRegion")
        or location.get("administrativeArea")
    )
    country = _location_part(
        location.get("country")
        or location.get("countryName")
        or location.get("addressCountry")
    )
    parts = []
    for part in (city, region, country):
        if part and part.lower() not in {item.lower() for item in parts}:
            parts.append(part)
    return ", ".join(parts) or None


def _location_from_card(card, search_location=None):
    locations = [loc for loc in (card.get("parsedLocations") or []) if isinstance(loc, dict)]
    if any(loc.get("isRemote") for loc in locations):
        evidence = next((_format_location(loc) for loc in locations if _format_location(loc)), None)
        return f"Remote — {evidence}" if evidence else "Remote"
    wanted_city = None
    if isinstance(search_location, dict):
        wanted_city = (search_location.get("city") or "").strip().lower()
    if wanted_city:
        for loc in locations:
            city = (loc.get("city") or "").strip()
            if city.lower() == wanted_city:
                return _format_location(loc)

    # A multi-location card: prefer a location HireSense serves (DFW) over the first listed.
    formatted = [_format_location(loc) for loc in locations]
    for value in formatted:
        if value and assess_job_location(value).accepted:
            return value
    return next((value for value in formatted if value), None)


def _location_from_posting(posting):
    loc_type = str(posting.get("jobLocationType") or "").upper()
    for place in _as_list(posting.get("jobLocation")):
        if not isinstance(place, dict):
            continue
        address = place.get("address") or {}
        if not isinstance(address, dict):
            continue
        formatted = _format_location(address)
        if formatted:
            return f"Remote — {formatted}" if loc_type == "TELECOMMUTE" else formatted
    for requirement in _as_list(posting.get("applicantLocationRequirements")):
        if isinstance(requirement, str):
            formatted = _location_part(requirement)
        elif isinstance(requirement, dict):
            formatted = _format_location(requirement) or _location_part(requirement.get("name"))
        else:
            formatted = ""
        if formatted:
            return f"Remote — {formatted}" if loc_type == "TELECOMMUTE" else formatted
    if loc_type == "TELECOMMUTE":
        return "Remote"
    return None


def _card_rejection(card, *, require_title_signal=False):
    """Why a search card can be dropped without fetching its posting, or None.

    Only decisions the card alone settles: a senior or clearly unrelated title, a
    location outside DFW with no remote option, and, on pages that list every kind
    of job, a title with no technology signal at all.
    """
    title = " ".join(str(card.get("jobTitle") or "").split())
    if title:
        experience = assess_job_experience(title)
        if experience.reason == "senior-level title signal":
            return experience.reason
        relevance = assess_job_relevance(title)
        if not relevance.relevant and relevance.reason.startswith(
            ("unrelated title signal", "primarily sales engineering")
        ):
            return relevance.reason
        if require_title_signal and not relevance.relevant:
            return "no technology signal in title on an all-jobs page"

    locations = [loc for loc in (card.get("parsedLocations") or []) if isinstance(loc, dict)]
    if locations and not any(loc.get("isRemote") for loc in locations):
        formatted = [_format_location(loc) for loc in locations]
        if not any(value and assess_job_location(value).accepted for value in formatted):
            return "outside DFW and not remote"
    return None


# --------------------------------------------------------------------------
# Posting details
# --------------------------------------------------------------------------

def _work_style(posting, card):
    loc_type = str(posting.get("jobLocationType") or "").upper()
    if loc_type == "TELECOMMUTE":
        return "Remote"
    locations = [loc for loc in (card.get("parsedLocations") or []) if isinstance(loc, dict)]
    if any(loc.get("isRemote") for loc in locations):
        return "Remote"
    description = (posting.get("description") or "").lower()
    if "hybrid" in description:
        return "Hybrid"
    if re.search(
        r"\b(?:fully remote|remote (?:role|position|job|work)|work(?:ing)? remotely|work from home)\b",
        description,
    ):
        return "Remote"
    return "On-site"


def _employment_types(raw):
    """Upper-case schema.org employment types, e.g. ["PART_TIME", "INTERN"]."""
    return [str(item).strip().upper().replace(" ", "_").replace("-", "_")
            for item in _as_list(raw) if str(item or "").strip()]


def _map_employment_type(raw, fallback=None):
    if raw is None or raw == "":
        return fallback
    if isinstance(raw, list):
        kinds = _employment_types(raw)
        for preferred in _EMPLOYMENT_TYPE_PRIORITY:
            if preferred in kinds:
                return _EMPLOYMENT_TYPE_MAP[preferred]
        mapped = [_map_employment_type(item) for item in raw]
        mapped = [item for item in mapped if item]
        return mapped[0] if mapped else fallback
    text = str(raw).strip()
    mapped = _EMPLOYMENT_TYPE_MAP.get(text.upper().replace(" ", "_"))
    if mapped:
        return mapped
    lower = text.lower()
    if "intern" in lower:
        return "Internship"
    if "part" in lower:
        return "Part-time"
    if "full" in lower:
        return "Full-time"
    return text or fallback


def _period_multiplier_from_unit(unit_text):
    unit = str(unit_text or "YEAR").upper()
    if "HOUR" in unit or unit in {"HR", "HRLY"}:
        return HOURLY
    if "DAY" in unit:
        return DAILY
    if "WEEK" in unit:
        return WEEKLY
    if "MONTH" in unit:
        return MONTHLY
    return YEARLY


def _coerce_number(value):
    if isinstance(value, (int, float)):
        return float(value)
    if not isinstance(value, str):
        return None
    try:
        return float(value.replace(",", "").strip())
    except ValueError:
        return None


def _midpoint(amounts):
    amounts = [amount for amount in amounts if amount is not None]
    if not amounts:
        return None
    return amounts[0] if len(amounts) == 1 else (min(amounts) + max(amounts)) / 2


def _pay_from_jobposting(posting):
    """(amount, periods-per-year) from schema.org baseSalary, or None."""
    base = posting.get("baseSalary")
    if isinstance(base, list):
        base = base[0] if base else None
    if not isinstance(base, dict):
        return None
    value = base.get("value")
    if isinstance(value, (int, float, str)):
        amount = _coerce_number(value)
        return (amount, _period_multiplier_from_unit(base.get("unitText"))) if amount else None
    if not isinstance(value, dict):
        return None
    amount = _midpoint([
        _coerce_number(value.get("minValue")),
        _coerce_number(value.get("maxValue")),
        _coerce_number(value.get("value")),
    ])
    if amount is None:
        return None
    return amount, _period_multiplier_from_unit(value.get("unitText") or base.get("unitText"))


def _pay_from_search_card(card):
    amount = _midpoint([_coerce_number(card.get("salaryMin")), _coerce_number(card.get("salaryMax"))])
    if amount is None:
        return None
    schedule = str(card.get("paySchedule") or "").lower()
    if "hour" in schedule:
        return amount, HOURLY
    if "day" in schedule:
        return amount, DAILY
    if "week" in schedule:
        return amount, WEEKLY
    if "month" in schedule:
        return amount, MONTHLY
    return amount, YEARLY


def _pay_from_description(description):
    salary_text = _extract_salary_from_description(description)
    if not salary_text:
        return None
    amounts = re.findall(r"\d[\d,]*(?:\.\d+)?\s*[kK]?", salary_text)
    values = [value for value in (_parse_salary_number(item) for item in amounts) if value]
    if not values:
        return None
    multiplier = _salary_period_multiplier(salary_text, description)
    if multiplier == YEARLY and _hourly_rate_pair_hint(salary_text, description):
        multiplier = HOURLY
    return _midpoint(values[:2]), multiplier


def _resolve_salary(posting, card, description, period=FULL_YEAR):
    """The stored salary: structured pay first, then the card, then the description."""
    for pay in (_pay_from_jobposting(posting), _pay_from_search_card(card), _pay_from_description(description)):
        if pay:
            value = pay_for_period(pay[0], pay[1], period)
            if value is not None:
                return value
    return None


# Kept for callers and tests that use the yearly helpers directly.
def _salary_from_jobposting(posting):
    pay = _pay_from_jobposting(posting)
    return pay_for_period(pay[0], pay[1]) if pay else None


def _salary_from_search_card(card):
    pay = _pay_from_search_card(card)
    return pay_for_period(pay[0], pay[1]) if pay else None


def _date_posted(posting, card):
    for raw in (posting.get("datePosted"), card.get("firstActiveAt")):
        if not raw:
            continue
        text = str(raw).strip()
        match = re.match(r"(\d{4}-\d{2}-\d{2})", text)
        if match:
            return match.group(1)
    return None


def _deadline_passed(posting, now=None):
    """True when the posting's validThrough (application deadline) is in the past."""
    raw = str(posting.get("validThrough") or "").strip()
    if not raw:
        return False
    try:
        valid_through = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return False
    if valid_through.tzinfo is None:
        valid_through = valid_through.replace(tzinfo=timezone.utc)
    return valid_through < (now or datetime.now(timezone.utc))


def _resolve_handshake_experience_level(job_type, title):
    """Keep Handshake scoped to internship + early-career roles."""
    title_text = (title or "").lower()
    type_text = str(job_type or "").strip().lower()

    if "intern" in title_text or "intern" in type_text or "co-op" in title_text or "coop" in title_text:
        return "Internship"
    if any(token in title_text for token in ("entry", "junior", "new grad", "early career", "associate")):
        return "Entry level"
    if _SENIOR_TITLE_RE.search(title_text):
        return None
    if type_text == "job":
        # Handshake is an early-career board; public "Job" listings are treated as entry level
        # unless the title is clearly senior.
        return "Entry level"
    return None


def _organization(posting):
    org = posting.get("hiringOrganization")
    if isinstance(org, list):
        org = org[0] if org else None
    return org


def _organization_name(posting):
    org = _organization(posting)
    if isinstance(org, dict):
        return org.get("name")
    if isinstance(org, str):
        return org
    return None


def _organization_logo(posting):
    org = _organization(posting)
    if not isinstance(org, dict):
        return None
    logo = org.get("logo")
    if isinstance(logo, list):
        logo = logo[0] if logo else None
    if isinstance(logo, dict):
        return logo.get("url") or logo.get("contentUrl")
    return logo if isinstance(logo, str) else None


def _application_link(job_id, posting, description):
    """Where to apply: the employer's own link when Handshake provides one, else the posting.

    Handshake's public data has no apply URL. An application/careers link in the
    description wins, then the employer's careers site (hiringOrganization.sameAs
    when it is a careers/jobs URL), then the Handshake posting itself.
    """
    public_url = _public_job_url(job_id)
    external = _extract_external_url_from_description(description)
    if external and "joinhandshake.com" not in external.lower():
        return external
    org = _organization(posting)
    same_as = org.get("sameAs") if isinstance(org, dict) else None
    if isinstance(same_as, list):
        same_as = next((item for item in same_as if isinstance(item, str)), None)
    if isinstance(same_as, str) and same_as:
        lowered = same_as.lower()
        if any(token in lowered for token in ("apply", "career", "careers", "jobs")):
            return same_as
    return public_url


def _reject(job_id, title, reason, **extra):
    details = "".join(f" {key}={value!r}" for key, value in extra.items())
    print(f"[handshake] rejected id={job_id} title={title!r} reason={reason}{details}", flush=True)
    return None


def _build_job(job_id, posting, card=None, search_location=None, now=None):
    """Turn a JobPosting (plus its search card) into a HireSense job, or None if out of scope."""
    card = card or {}
    job_title = card.get("jobTitle") or _clean_job_title(posting.get("title"))
    company = card.get("employerName") or _organization_name(posting)
    description = _html_to_text(posting.get("description"))
    if _deadline_passed(posting, now):
        return _reject(job_id, job_title, "application deadline passed")

    kinds = _employment_types(posting.get("employmentType"))
    job_type = _map_employment_type(posting.get("employmentType"), fallback=card.get("jobType"))
    source_level = card.get("jobType") or job_type
    experience = assess_job_experience(job_title, description, source_level)
    # Handshake's public early-career board labels some non-senior roles simply
    # as "Job". Preserve that source signal after explicit senior/years checks.
    if not experience.accepted and str(source_level or "").strip().lower() == "job":
        legacy_level = _resolve_handshake_experience_level(source_level, job_title)
        if legacy_level:
            experience = assess_job_experience(
                f"Entry level {job_title or ''}", description, "Entry level"
            )
    if not experience.accepted:
        return _reject(job_id, job_title, experience.reason)
    experience_level = experience.level
    # Entry-level career jobs only: a non-internship that is part-time, temporary,
    # volunteer, or per diem (and never full-time) is a student job, not a first career job.
    if experience_level != "Internship" and kinds and not {"FULL_TIME", "FULLTIME", "CONTRACTOR", "CONTRACT"} & set(kinds):
        return _reject(job_id, job_title, "not a full-time role", employment_type=job_type)

    relevance = assess_job_relevance(job_title, description)
    if not relevance.relevant:
        return _reject(job_id, job_title, relevance.reason)

    # Internships are paid for their own length (a summer internship is not a year
    # of pay); career jobs store a yearly figure.
    period = (
        internship_pay_period(job_title, description, kinds)
        if experience_level == "Internship"
        else FULL_YEAR
    )
    salary = _resolve_salary(posting, card, description, period)

    location = _location_from_card(card, search_location)
    posting_location = _location_from_posting(posting)
    # A remote card usually carries no place at all; the posting's own location
    # (e.g. applicantLocationRequirements: USA) is the evidence the policy needs.
    if not location or (location == "Remote" and posting_location):
        location = posting_location or location
    work_style = _work_style(posting, card)
    location_decision = assess_job_geography(location, work_style, description)
    if not location_decision.accepted:
        return _reject(job_id, job_title, location_decision.reason, location=location)

    return {
        "source": "handshake",
        "source_job_id": str(job_id) if job_id is not None else None,
        "job_title": job_title,
        "company": company,
        "company_logo_url": _organization_logo(posting),
        "location": "Remote — United States" if location_decision.category == "Remote" else location,
        "salary": salary,
        "date_posted": _date_posted(posting, card),
        "application_link": _application_link(job_id, posting, description),
        "job_description": description,
        "skills": [],
        "job_type": job_type,
        "experience_level": experience_level,
        "work_style": "Remote" if location_decision.category == "Remote" else work_style,
    }


def _fetch_posting(job_id, session, deadline=None):
    """Fetch a public posting. Returns (posting, outcome).

    outcome: "ok", "gone" (404/410), "rate_limited", "blocked" (other refusals or a
    challenge page), "structure_changed" (200 without a JobPosting), or "deadline".
    """
    response = _get_with_retries(session, _public_job_url(job_id), deadline=deadline)
    if response is None:
        return None, "deadline"
    status = response.status_code
    if status in (404, 410):
        return None, "gone"
    if status == 429:
        return None, "rate_limited"
    if status != 200:
        return None, "blocked"
    posting = _parse_jobposting_ld(response.text)
    if posting:
        return posting, "ok"
    if _looks_like_challenge(response.text):
        return None, "blocked"
    return None, "structure_changed"


def _extract_details_from_posting(job_id, session, card=None, search_location=None, deadline=None):
    """Fetch and build one posting (compatibility helper; parse_job_handshake reports outcomes)."""
    posting, outcome = _fetch_posting(job_id, session, deadline)
    if outcome != "ok":
        return None
    return _build_job(job_id, posting, card, search_location)


# --------------------------------------------------------------------------
# Crawl one starting page
# --------------------------------------------------------------------------

def _fail(stats, code, message):
    stats["errors"] += 1
    stats["error_code"] = stats.get("error_code") or code
    if code == "rate_limited":
        stats["rate_limited"] = True
    print(f"[handshake] {message} (error_code={code})", flush=True)


def _crawl_listing(listing, session, stats, deadline, jobs):
    """Fetch one listing. Returns its outcome for the consecutive-block counter."""
    job_id = listing["job_id"]
    posting, outcome = _fetch_posting(job_id, session, deadline)
    if outcome == "ok":
        data = _build_job(job_id, posting, listing.get("card") or {}, listing.get("search_location"))
        if data and data["job_title"] and data["company"]:
            jobs.append(data)
            stats["accepted"] += 1
        else:
            stats["skipped"] += 1
    elif outcome == "gone":
        stats["skipped"] += 1
        print(f"[handshake] posting gone id={job_id}", flush=True)
    elif outcome == "structure_changed":
        _fail(stats, "structure_changed", f"posting id={job_id} has no JobPosting data; page layout may have changed")
    elif outcome in ("blocked", "rate_limited"):
        _SEEN_JOB_IDS.discard(job_id)  # Not handled: a later page may retry it.
        _fail(stats, outcome, f"posting id={job_id} refused")
    elif outcome == "deadline":
        _SEEN_JOB_IDS.discard(job_id)
    return outcome


def parse_job_handshake(start_url, max_jobs=60, time_limit_sec=None, stats=None):
    """Crawl one Handshake search page (or a single public posting URL).

    stats receives discovered, accepted, skipped (filtered out or gone), errors,
    and, when something went wrong, error_code ("search_page_missing", "blocked",
    "rate_limited", "structure_changed", "network_error", "http_<status>") and
    rate_limited.
    """
    stats = stats if stats is not None else {}
    stats.update({"discovered": 0, "accepted": 0, "skipped": 0, "errors": 0,
                  "prefiltered": 0, "duplicates": 0})
    jobs = []
    deadline = (
        time.monotonic() + time_limit_sec if time_limit_sec and time_limit_sec > 0 else None
    )
    direct_job_id = _job_id_from_url(start_url)

    with requests.Session() as session:
        session.headers.update(HEADERS)

        if direct_job_id:
            stats["discovered"] = 1
            try:
                _crawl_listing({"job_id": direct_job_id, "card": {}}, session, stats, deadline, jobs)
            except requests.RequestException as exc:
                _fail(stats, "network_error", f"detail request failed: {type(exc).__name__}")
            return jobs

        search_url = start_url
        parsed = urlparse(start_url)
        if not parsed.scheme:
            search_url = urljoin(f"{PUBLIC_BASE}/", start_url)

        try:
            search_response = _get_with_retries(session, search_url, deadline=deadline)
        except requests.RequestException as exc:
            _fail(stats, "network_error", f"search request failed: {type(exc).__name__}")
            return jobs
        if search_response is None:
            _fail(stats, "timeout", "search stopped: time budget used before the page loaded")
            return jobs
        status = search_response.status_code
        if status == 404:
            _fail(stats, "search_page_missing",
                  f"search page no longer exists: {search_url} (remove it from HANDSHAKE_URLS)")
            return jobs
        if status == 429:
            _fail(stats, "rate_limited", "search page rate limited")
            return jobs
        if status != 200:
            _fail(stats, f"http_{status}", f"search stopped: HTTP {status}")
            return jobs

        listings, info = _extract_search_page(search_response.text)
        if info["structure"] == "unknown":
            if _looks_like_challenge(search_response.text):
                _fail(stats, "blocked", "search page returned a bot challenge")
            else:
                _fail(stats, "structure_changed", "search page has no job cards or job links; layout may have changed")
            return jobs
        if info["structure"] == "links":
            _fail(stats, "structure_changed",
                  "search page card data missing; continuing with job links only")

        stats["discovered"] = len(listings)
        consecutive_blocks = 0
        for listing in listings:
            if len(jobs) >= max_jobs or _time_up(deadline):
                break
            job_id = listing["job_id"]
            if job_id in _SEEN_JOB_IDS:
                stats["duplicates"] += 1
                continue
            reason = _card_rejection(listing.get("card") or {},
                                     require_title_signal=not info["role_filtered"])
            if reason:
                stats["prefiltered"] += 1
                stats["skipped"] += 1
                _SEEN_JOB_IDS.add(job_id)
                continue
            if not _sleep(JOB_DETAIL_DELAY_SEC, deadline):
                break
            _SEEN_JOB_IDS.add(job_id)
            try:
                outcome = _crawl_listing(listing, session, stats, deadline, jobs)
            except requests.RequestException as exc:
                _SEEN_JOB_IDS.discard(job_id)
                _fail(stats, "network_error", f"detail request failed id={job_id}: {type(exc).__name__}")
                outcome = "blocked"
            except Exception as exc:
                stats["errors"] += 1
                print(f"[handshake] parser error id={job_id}: {exc}", flush=True)
                outcome = "error"
            if outcome == "deadline":
                break
            consecutive_blocks = consecutive_blocks + 1 if outcome in ("blocked", "rate_limited") else 0
            if consecutive_blocks >= CONSECUTIVE_BLOCK_LIMIT:
                print(f"[handshake] {consecutive_blocks} postings refused in a row; stopping this search",
                      flush=True)
                break

        print(
            f"[handshake] page done cards={stats['discovered']} prefiltered={stats['prefiltered']} "
            f"already_seen={stats['duplicates']} accepted={stats['accepted']} errors={stats['errors']}",
            flush=True,
        )

    return jobs
