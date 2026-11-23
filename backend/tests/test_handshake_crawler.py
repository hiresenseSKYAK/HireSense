import json
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

from crawler.parsers import handshake
from crawler.parsers.handshake import (
    _build_job, _card_rejection, _extract_search_page, _map_employment_type,
    discover_search_urls, parse_job_handshake, reset_seen_jobs, select_search_urls,
)
from services.job_pay import (
    HOURLY, MONTHLY, YEARLY, SUMMER_INTERNSHIP_WEEKS,
    internship_pay_period, pay_for_period,
)
from services.job_relevance import assess_job_relevance

NOW = datetime(2026, 11, 22, tzinfo=timezone.utc)
ROLES = ("computer-science", "software-engineering", "graphic-design", "web-it")
GEOS = ("dallas-tx", "fort-worth-tx", "remote")
EMPLOYERS = ("texas-instruments",)


class FakeResponse:
    def __init__(self, status_code=200, text=""):
        self.status_code = status_code
        self.text = text


class FakeSession:
    """Serves canned responses by URL and records every request."""

    def __init__(self, routes):
        self.routes = routes
        self.headers = {}
        self.requested = []

    def get(self, url, params=None, timeout=None):
        self.requested.append(url)
        route = self.routes.get(url, FakeResponse(404, "<title>Handshake</title>"))
        return route(url) if callable(route) else route

    def close(self):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def search_html(cards, *, role_ids=(64,), location=None, employer=False):
    props = (
        {"employerJobsPageData": {"jobs": cards, "totalCount": len(cards)}}
        if employer else
        {"jobs": cards, "totalCount": len(cards), "jobCategoryIds": list(role_ids),
         "location": location or {"city": "Dallas", "state": "Texas"}}
    )
    data = {"props": {"pageProps": props}}
    return f'<html><script id="__NEXT_DATA__" type="application/json">{json.dumps(data)}</script></html>'


def card(job_id, title="Software Engineer Intern", job_type="Internship", city="Dallas", state="Texas", remote=False):
    return {
        "jobTitle": title, "jobType": job_type, "employerName": "Example Co",
        "publicUrl": f"https://app.joinhandshake.com/public/jobs/{job_id}",
        "parsedLocations": [{"city": city, "state": state, "isRemote": remote}],
    }


def posting(title="Software Engineer Intern", description="Build Python APIs with Git and CI/CD.",
            employment_type=("INTERN",), salary=None, valid_through="2026-12-31T00:00:00Z",
            locality="Dallas", region="Texas"):
    node = {
        "@type": "JobPosting", "title": f"{title} | Example Co | Handshake",
        "description": f"<p>{description}</p>", "datePosted": "2026-11-18T00:00:00Z",
        "validThrough": valid_through, "employmentType": list(employment_type),
        "hiringOrganization": {"name": "Example Co", "sameAs": "https://example.com/"},
        "jobLocation": {"address": {"addressLocality": locality, "addressRegion": region,
                                    "addressCountry": "United States"}},
    }
    if salary:
        node["baseSalary"] = {"value": {"minValue": salary[0], "maxValue": salary[1], "unitText": salary[2]}}
    return node


def posting_html(node):
    return f'<html><script type="application/ld+json" nonce="x">{json.dumps(node)}</script></html>'


def job_url(job_id):
    return f"https://app.joinhandshake.com/public/jobs/{job_id}"


SEARCH = "https://joinhandshake.com/internships/dallas-tx/computer-science/"


class HandshakeCrawlerTestCase(unittest.TestCase):
    def setUp(self):
        reset_seen_jobs()
        patches = [
            patch.object(handshake, "JOB_DETAIL_DELAY_SEC", 0),
            patch("crawler.parsers.linkedin.SEARCH_429_RETRY_SEC", 0),
        ]
        for item in patches:
            item.start()
            self.addCleanup(item.stop)

    def crawl(self, routes, url=SEARCH, max_jobs=20):
        session = FakeSession(routes)
        stats = {}
        with patch.object(handshake.requests, "Session", return_value=session):
            jobs = parse_job_handshake(url, max_jobs=max_jobs, time_limit_sec=60, stats=stats)
        return jobs, stats, session


class DiscoveryTests(unittest.TestCase):
    def test_selects_in_scope_pages_in_priority_order(self):
        urls = [
            "https://joinhandshake.com/find-jobs/role/web-it/",
            "https://joinhandshake.com/find-jobs/e/texas-instruments/",
            "https://joinhandshake.com/find-jobs/e/walmart/",
            "https://joinhandshake.com/find-jobs/remote/",
            "https://joinhandshake.com/find-jobs/remote/software-engineering/",
            "https://joinhandshake.com/find-jobs/dallas-tx/nursing/",
            "https://joinhandshake.com/find-jobs/houston-tx/software-engineering/",
            "https://joinhandshake.com/find-jobs/dallas-tx/web-it/",
            "https://joinhandshake.com/internships/dallas-tx/computer-science/",
            "https://joinhandshake.com/blog/some-post/",
        ]
        selected = select_search_urls(urls, families=("internships", "find-jobs"),
                                      geos=GEOS, roles=ROLES, employers=EMPLOYERS)
        self.assertEqual(selected, [
            "https://joinhandshake.com/internships/dallas-tx/computer-science/",
            "https://joinhandshake.com/find-jobs/dallas-tx/web-it/",
            "https://joinhandshake.com/find-jobs/remote/software-engineering/",
            "https://joinhandshake.com/find-jobs/remote/",
            "https://joinhandshake.com/find-jobs/e/texas-instruments/",
            "https://joinhandshake.com/find-jobs/role/web-it/",
        ])

    def test_reads_sitemap_index_and_skips_job_sitemaps(self):
        index = ("<sitemapindex><sitemap><loc>https://joinhandshake.com/sitemap-0.xml</loc></sitemap>"
                 "<sitemap><loc>https://joinhandshake.com/api/handshake-public-jobs.xml</loc></sitemap>"
                 "</sitemapindex>")
        part = ("<urlset><url><loc>https://joinhandshake.com/find-jobs/remote/web-it/</loc></url>"
                "<url><loc>https://joinhandshake.com/find-jobs/remote/nursing/</loc></url></urlset>")
        session = FakeSession({
            "https://joinhandshake.com/sitemap.xml": FakeResponse(200, index),
            "https://joinhandshake.com/sitemap-0.xml": FakeResponse(200, part),
        })
        urls = discover_search_urls("https://joinhandshake.com/sitemap.xml", families=("internships", "find-jobs"),
                                    geos=GEOS, roles=ROLES, employers=EMPLOYERS, session=session)
        self.assertEqual(urls, ["https://joinhandshake.com/find-jobs/remote/web-it/"])
        self.assertNotIn("https://joinhandshake.com/api/handshake-public-jobs.xml", session.requested)

    def test_sitemap_failure_returns_none(self):
        session = FakeSession({"https://joinhandshake.com/sitemap.xml": FakeResponse(503, "")})
        self.assertIsNone(discover_search_urls("https://joinhandshake.com/sitemap.xml",
                                               families=("find-jobs",), geos=GEOS, roles=ROLES,
                                               employers=EMPLOYERS, session=session))


class SearchPageTests(unittest.TestCase):
    def test_role_page_cards(self):
        listings, info = _extract_search_page(search_html([card(1), card(2)]))
        self.assertEqual([item["job_id"] for item in listings], ["1", "2"])
        self.assertEqual(info, {"structure": "cards", "role_filtered": True})

    def test_employer_page_cards_are_not_role_filtered(self):
        listings, info = _extract_search_page(search_html([card(7)], employer=True))
        self.assertEqual([item["job_id"] for item in listings], ["7"])
        self.assertFalse(info["role_filtered"])

    def test_links_fallback_and_unknown_layout(self):
        listings, info = _extract_search_page('<a href="https://app.joinhandshake.com/public/jobs/9">x</a>')
        self.assertEqual(([item["job_id"] for item in listings], info["structure"]), (["9"], "links"))
        self.assertEqual(_extract_search_page("<html>nothing</html>")[1]["structure"], "unknown")

    def test_card_prefilter(self):
        self.assertEqual(_card_rejection(card(1, title="Senior Software Engineer")), "senior-level title signal")
        self.assertIn("unrelated title signal", _card_rejection(card(1, title="Accounting Intern")))
        self.assertEqual(_card_rejection(card(1, city="Seattle", state="Washington")), "outside DFW and not remote")
        self.assertIsNone(_card_rejection(card(1, city="", state="", remote=True)))
        self.assertIsNone(_card_rejection(card(1, title="Operations Associate")))
        self.assertIsNotNone(_card_rejection(card(1, title="Operations Associate"), require_title_signal=True))
        self.assertIsNone(_card_rejection(card(1, title="Graphic Designer"), require_title_signal=True))


class CrawlOutcomeTests(HandshakeCrawlerTestCase):
    def test_missing_search_page_is_an_error_with_a_code(self):
        jobs, stats, _ = self.crawl({SEARCH: FakeResponse(404, "")})
        self.assertEqual((jobs, stats["errors"], stats["error_code"]), ([], 1, "search_page_missing"))

    def test_challenge_page_is_reported_as_blocked(self):
        jobs, stats, _ = self.crawl({SEARCH: FakeResponse(200, "<title>Just a moment...</title> cf-chl")})
        self.assertEqual(stats["error_code"], "blocked")

    def test_changed_layout_is_reported(self):
        _, stats, _ = self.crawl({SEARCH: FakeResponse(200, "<html>new layout</html>")})
        self.assertEqual(stats["error_code"], "structure_changed")

    def test_rate_limited_search_sets_the_flag(self):
        _, stats, _ = self.crawl({SEARCH: FakeResponse(429, "")})
        self.assertTrue(stats["rate_limited"])

    def test_accepts_jobs_and_counts_gone_postings_as_skipped(self):
        routes = {
            SEARCH: FakeResponse(200, search_html([card(1), card(2)])),
            job_url(1): FakeResponse(200, posting_html(posting())),
            job_url(2): FakeResponse(404, ""),
        }
        jobs, stats, _ = self.crawl(routes)
        self.assertEqual([job["source_job_id"] for job in jobs], ["1"])
        self.assertEqual((stats["accepted"], stats["skipped"], stats["errors"]), (1, 1, 0))
        self.assertNotIn("error_code", stats)

    def test_refused_postings_are_errors_and_stop_the_search(self):
        cards = [card(i) for i in range(1, 7)]
        routes = {SEARCH: FakeResponse(200, search_html(cards))}
        routes.update({job_url(i): FakeResponse(403, "") for i in range(1, 7)})
        jobs, stats, session = self.crawl(routes)
        self.assertEqual(stats["error_code"], "blocked")
        self.assertEqual(stats["errors"], handshake.CONSECUTIVE_BLOCK_LIMIT)
        self.assertEqual(sum(url.startswith(job_url("")) for url in session.requested),
                         handshake.CONSECUTIVE_BLOCK_LIMIT)

    def test_posting_without_jobposting_is_structure_changed(self):
        routes = {SEARCH: FakeResponse(200, search_html([card(1)])),
                  job_url(1): FakeResponse(200, "<html>no data</html>")}
        _, stats, _ = self.crawl(routes)
        self.assertEqual((stats["errors"], stats["error_code"]), (1, "structure_changed"))

    def test_prefiltered_cards_and_repeats_are_never_fetched(self):
        other = "https://joinhandshake.com/internships/remote/computer-science/"
        routes = {
            SEARCH: FakeResponse(200, search_html([card(1), card(2, title="Senior Data Engineer"),
                                                   card(3, city="Austin")])),
            other: FakeResponse(200, search_html([card(1)])),
            job_url(1): FakeResponse(200, posting_html(posting())),
        }
        session = FakeSession(routes)
        with patch.object(handshake.requests, "Session", return_value=session):
            first = parse_job_handshake(SEARCH, max_jobs=20, time_limit_sec=60, stats={})
            stats = {}
            second = parse_job_handshake(other, max_jobs=20, time_limit_sec=60, stats=stats)
        self.assertEqual(len(first), 1)
        self.assertEqual((second, stats["duplicates"]), ([], 1))
        self.assertEqual([url for url in session.requested if "/public/jobs/" in url], [job_url(1)])


class PostingTests(unittest.TestCase):
    def build(self, node, card_data=None):
        return _build_job("1", node, card_data or card(1), {"city": "Dallas"}, now=NOW)

    def test_intern_is_preferred_over_part_time(self):
        self.assertEqual(_map_employment_type(["PART_TIME", "INTERN"]), "Internship")
        self.assertEqual(_map_employment_type(["PART_TIME", "FULL_TIME"]), "Full-time")

    def test_full_time_entry_level_job_is_accepted(self):
        job = self.build(posting(title="Software Engineer I", employment_type=("FULL_TIME",)),
                         card(1, title="Software Engineer I", job_type="Job"))
        self.assertEqual((job["experience_level"], job["job_type"]), ("Entry level", "Full-time"))

    def test_part_time_only_career_job_is_rejected(self):
        job = self.build(posting(title="IT Help Desk Assistant", employment_type=("PART_TIME",)),
                         card(1, title="IT Help Desk Assistant", job_type="Job"))
        self.assertIsNone(job)

    def test_remote_card_uses_the_postings_country_evidence(self):
        node = posting()
        node.pop("jobLocation")
        node.update(jobLocationType="TELECOMMUTE",
                    applicantLocationRequirements={"@type": "Country", "name": "USA"})
        job = self.build(node, card(1, city=None, state=None, remote=True))
        self.assertEqual((job["location"], job["work_style"]), ("Remote — United States", "Remote"))

    def test_expired_application_deadline_is_rejected(self):
        self.assertIsNone(self.build(posting(valid_through="2026-11-01T00:00:00Z")))

    def test_graphic_design_job_is_in_scope(self):
        job = self.build(posting(title="Graphic Designer", description="Create assets in Figma and Adobe Illustrator.",
                                 employment_type=("FULL_TIME",)),
                         card(1, title="Graphic Designer", job_type="Job"))
        self.assertIsNotNone(job)

    def test_summer_internship_salary_covers_the_summer_only(self):
        job = self.build(posting(title="Summer 2027 Software Engineering Intern", salary=(20, 30, "HOUR")),
                         card(1, title="Summer 2027 Software Engineering Intern"))
        self.assertEqual(job["salary"], 25 * 40 * SUMMER_INTERNSHIP_WEEKS)

    def test_year_round_internship_salary_is_unchanged(self):
        job = self.build(posting(salary=(20, 30, "HOUR")))
        self.assertEqual(job["salary"], 25 * 2080)

    def test_application_link_prefers_careers_site_then_handshake(self):
        careers = posting()
        careers["hiringOrganization"]["sameAs"] = "https://example.com/careers"
        self.assertEqual(self.build(careers)["application_link"], "https://example.com/careers")
        self.assertEqual(self.build(posting())["application_link"], job_url(1))


class InternshipPayTests(unittest.TestCase):
    def test_summer_default_length(self):
        period = internship_pay_period("Summer Intern", "Join our team.")
        self.assertEqual((period.weeks, period.hours_per_week), (SUMMER_INTERNSHIP_WEEKS, 40))

    def test_stated_length_and_hours(self):
        period = internship_pay_period(
            "Software Intern", "This 10-week summer program runs June to August, 30 hours per week.")
        self.assertEqual((period.weeks, period.hours_per_week), (10, 30))

    def test_week_ranges_months_and_number_words(self):
        self.assertEqual(internship_pay_period("Intern", "A 10-12 week internship.").weeks, 11)
        self.assertAlmostEqual(internship_pay_period("Intern", "A three month summer internship.").weeks, 13)

    def test_time_off_and_experience_are_not_lengths(self):
        text = "Interns get 2 weeks of PTO. Requires 6 months of experience. Ongoing internship."
        self.assertEqual(internship_pay_period("Intern", text).weeks, 52)

    def test_part_time_internship_hours(self):
        self.assertEqual(internship_pay_period("Intern", "", ["PART_TIME", "INTERN"]).hours_per_week, 20)

    def test_pay_for_period(self):
        summer = internship_pay_period("Summer Intern")
        self.assertEqual(pay_for_period(25, HOURLY, summer), 12000)
        self.assertEqual(pay_for_period(4000, MONTHLY, summer), round(4000 * 12 * 12 / 52))
        self.assertEqual(pay_for_period(60000, YEARLY), 60000)
        self.assertIsNone(pay_for_period(5, YEARLY))
        self.assertIsNone(pay_for_period(4, HOURLY))  # $8,320 a year is below the yearly floor.


class BroaderRelevanceTests(unittest.TestCase):
    def test_technology_adjacent_titles(self):
        for title in ("Graphic Designer", "UX Design Intern", "Product Designer - New Grad", "Data Analyst",
                      "IT Help Desk Technician", "Marketing Graphic Design Intern", "Business Intelligence Analyst",
                      "Technical Writer", "Robotics Engineering Intern", "Technology Analyst Program"):
            with self.subTest(title=title):
                self.assertTrue(assess_job_relevance(title).relevant)

    def test_more_technology_adjacent_titles(self):
        for title in ("Front End Developer Intern", "Backend Engineer - New Grad", "Web Designer", "Video Editor",
                      "CAD Drafter", "Bioinformatics Intern", "IT Audit Intern", "SOC Analyst I",
                      "Marketing Web Specialist", "Telecommunications Technician"):
            with self.subTest(title=title):
                self.assertTrue(assess_job_relevance(title).relevant)

    def test_still_rejected(self):
        for title in ("Marketing Intern", "Sales Data Analyst", "Pharmacy Technology Intern",
                      "Mechanical Engineering Intern", "Digital Marketing Intern", "Security Officer",
                      "Content Writer", "Store Associate"):
            with self.subTest(title=title):
                self.assertFalse(assess_job_relevance(title).relevant)


if __name__ == "__main__":
    unittest.main()
