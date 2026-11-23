import unittest

from crawler.sources import (
    DEFAULT_SOURCE_TIME_LIMITS_SEC,
    DIRECT_ATS_SOURCES,
    HANDSHAKE_URLS,
    LINKEDIN_URLS,
    PER_SEARCH_TIME_LIMIT_SEC,
    source_urls,
)


class SourceConfigurationTests(unittest.TestCase):
    def test_linkedin_has_dallas_and_remote_coverage(self):
        self.assertGreaterEqual(len(LINKEDIN_URLS), 20)
        self.assertTrue(any("Dallas-Fort" in url for url in LINKEDIN_URLS))
        self.assertTrue(any("f_WT=2" in url for url in LINKEDIN_URLS))

    def test_all_sources_are_included(self):
        configured = source_urls("all")
        self.assertEqual(len(configured), len(LINKEDIN_URLS) + len(HANDSHAKE_URLS) + len(DIRECT_ATS_SOURCES) + 2)

    def test_direct_sources_are_public_https_and_bounded(self):
        self.assertGreaterEqual(len(DIRECT_ATS_SOURCES), 3)
        self.assertLessEqual(len(DIRECT_ATS_SOURCES), 10)
        self.assertEqual({item.provider for item in DIRECT_ATS_SOURCES}, {"greenhouse", "lever", "ashby"})
        self.assertTrue(all(item.url.startswith("https://") and item.company for item in DIRECT_ATS_SOURCES))

    def test_handshake_fallback_pages_match_the_discovery_rules(self):
        from crawler.parsers.handshake import select_search_urls
        from crawler.sources import (
            HANDSHAKE_EMPLOYER_SLUGS, HANDSHAKE_FAMILIES, HANDSHAKE_GEOS, HANDSHAKE_ROLE_SLUGS,
        )

        selected = select_search_urls(
            HANDSHAKE_URLS, families=HANDSHAKE_FAMILIES, geos=HANDSHAKE_GEOS,
            roles=HANDSHAKE_ROLE_SLUGS, employers=HANDSHAKE_EMPLOYER_SLUGS,
        )
        self.assertEqual(set(selected), set(HANDSHAKE_URLS))
        self.assertEqual(len(set(HANDSHAKE_URLS)), len(HANDSHAKE_URLS))
        self.assertTrue(any("/find-jobs/" in url for url in HANDSHAKE_URLS))
        self.assertTrue(any("/graphic-design/" in url for url in HANDSHAKE_URLS))

    def test_handshake_rotation_keeps_core_first_and_covers_every_page(self):
        from crawler.parsers.handshake import CORE_TIER_MAX, search_url_tier
        from crawler.sources import (
            HANDSHAKE_CORE_ROLE_SLUGS, HANDSHAKE_EMPLOYER_SLUGS, HANDSHAKE_GEOS, HANDSHAKE_ROLE_SLUGS,
            HANDSHAKE_RUNS_PER_DAY, rotate_handshake_urls,
        )

        def is_core(url):
            return search_url_tier(url, geos=HANDSHAKE_GEOS, roles=HANDSHAKE_ROLE_SLUGS,
                                   employers=HANDSHAKE_EMPLOYER_SLUGS,
                                   core_roles=HANDSHAKE_CORE_ROLE_SLUGS) <= CORE_TIER_MAX

        core = [url for url in HANDSHAKE_URLS if is_core(url)]
        firsts = set()
        for slot in range(HANDSHAKE_RUNS_PER_DAY):
            rotated = rotate_handshake_urls(HANDSHAKE_URLS, slot)
            self.assertEqual(sorted(rotated), sorted(HANDSHAKE_URLS))
            self.assertEqual(list(rotated[:len(core)]), core)
            firsts.add(rotated[len(core)])
        self.assertEqual(len(firsts), HANDSHAKE_RUNS_PER_DAY)
        self.assertIn("https://joinhandshake.com/internships/dallas-tx/computer-science/", core)
        self.assertNotIn("https://joinhandshake.com/find-jobs/role/marketing/", core)

    def test_handshake_covers_adjacent_categories_and_all_employers(self):
        self.assertIn("https://joinhandshake.com/find-jobs/role/mechanical-engineering/", HANDSHAKE_URLS)
        self.assertIn("https://joinhandshake.com/find-jobs/e/walmart/", HANDSHAKE_URLS)
        self.assertGreater(len(HANDSHAKE_URLS), 100)

    def test_handshake_specs_do_not_touch_the_network_by_default(self):
        from unittest.mock import patch

        with patch("crawler.parsers.handshake.discover_search_urls") as discover:
            urls = [url for provider, url in source_urls("handshake")]
        discover.assert_not_called()
        self.assertEqual(urls, list(HANDSHAKE_URLS))

    def test_handshake_discovery_falls_back_to_the_built_in_list(self):
        from unittest.mock import patch
        from crawler.sources import handshake_search_urls

        with patch("crawler.parsers.handshake.discover_search_urls", return_value=None):
            self.assertEqual(sorted(handshake_search_urls(discover=True)), sorted(HANDSHAKE_URLS))
        live = ("https://joinhandshake.com/find-jobs/remote/web-it/",)
        with patch("crawler.parsers.handshake.discover_search_urls", return_value=list(live)):
            self.assertEqual(handshake_search_urls(discover=True), live)

    def test_scheduled_source_budgets_fit_workflow_timeout(self):
        # The workflow timeout is 45 minutes. Reserve at least ten minutes for
        # checkout, dependency installation, migrations, and reporting.
        scheduled_seconds = (
            DEFAULT_SOURCE_TIME_LIMITS_SEC["linkedin"]
            + DEFAULT_SOURCE_TIME_LIMITS_SEC["handshake"]
            + DEFAULT_SOURCE_TIME_LIMITS_SEC["ats"]
        )
        self.assertLessEqual(scheduled_seconds, 35 * 60)
        self.assertLessEqual(PER_SEARCH_TIME_LIMIT_SEC, 3 * 60)


if __name__ == "__main__":
    unittest.main()
