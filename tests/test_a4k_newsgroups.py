import json
import os
import sys
import tempfile
import unittest
import zipfile
from unittest.mock import MagicMock
from unittest.mock import Mock
from unittest.mock import patch

import requests

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SEREN_ROOT = os.environ.get(
    "SEREN_ROOT",
    "/Users/arcsur/.gemini/antigravity/worktrees/SerenDevelopment/premiumize_newsgroups_feasibility",
)
for path in (REPO_ROOT, SEREN_ROOT):
    if os.path.isdir(path) and path not in sys.path:
        sys.path.insert(0, path)

import build_zip  # noqa: E402
import tests.monkey_patch  # noqa: E402, F401
from providerModules.a4kNewsgroups import common  # noqa: E402
from providers.a4kNewsgroups.en import get_direct  # noqa: E402
from providers.a4kNewsgroups.en import get_usenet  # noqa: E402
from providers.a4kNewsgroups.en.direct import easynews  # noqa: E402
from providers.a4kNewsgroups.en.usenet import newznab  # noqa: E402
from resources.lib.debrid.torbox import TorBox  # noqa: E402
from resources.lib.modules import getSources  # noqa: E402
from resources.lib.modules.exceptions import PreemptiveCancellation  # noqa: E402
from resources.lib.modules.providers import install_manager  # noqa: E402
from resources.lib.modules.providers.settings import SettingsManager  # noqa: E402
from tests.seren_test_case import SerenTestCase  # noqa: E402

MOVIE_RSS_XML = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:newznab="http://www.newznab.com/DTD/2010/feeds/attributes/">
  <channel>
    <item>
      <title>Inception.2010.2160p.UHD.BluRay.x265</title>
      <enclosure url="https://api.nzbgeek.info/api?t=get&amp;id=1001&amp;apikey=SECRET1" length="21474836480" type="application/x-nzb"/>
      <newznab:attr name="grabs" value="125"/>
      <newznab:attr name="password" value="0"/>
    </item>
    <item>
      <title>Inception.2010.1080p.Passworded.Release</title>
      <enclosure url="https://api.nzbgeek.info/api?t=get&amp;id=1002&amp;apikey=SECRET1" length="10737418240" type="application/x-nzb"/>
      <newznab:attr name="password" value="1"/>
    </item>
    <item>
      <title>Inception.2010.1080p.Sample</title>
      <enclosure url="https://api.nzbgeek.info/api?t=get&amp;id=1003&amp;apikey=SECRET1" length="52428800" type="application/x-nzb"/>
    </item>
  </channel>
</rss>
"""

MOVIE_RSS_SLOT2_XML = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:newznab="http://www.newznab.com/DTD/2010/feeds/attributes/">
  <channel>
    <item>
      <title>Inception.2010.1080p.BluRay.x264</title>
      <link>http://192.168.1.10:5076/getnzb/api/2001?apikey=HYDRAKEY</link>
      <newznab:attr name="size" value="8589934592"/>
      <newznab:attr name="grabs" value="80"/>
    </item>
  </channel>
</rss>
"""

EPISODE_RSS_XML = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:newznab="http://www.newznab.com/DTD/2010/feeds/attributes/">
  <channel>
    <item>
      <title>The.Show.S01E02.1080p.WEB-DL.x264</title>
      <enclosure url="https://api.nzbgeek.info/api?t=get&amp;id=3001&amp;apikey=SECRET1" length="2147483648" type="application/x-nzb"/>
      <newznab:attr name="grabs" value="55"/>
    </item>
  </channel>
</rss>
"""

SEASON_PACK_RSS_XML = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:newznab="http://www.newznab.com/DTD/2010/feeds/attributes/">
  <channel>
    <item>
      <title>The.Show.Season.01.1080p.BluRay.x264</title>
      <enclosure url="https://api.nzbgeek.info/api?t=get&amp;id=3002&amp;apikey=SECRET1" length="21474836480" type="application/x-nzb"/>
      <newznab:attr name="grabs" value="30"/>
    </item>
  </channel>
</rss>
"""


class NewznabUnitTest(SerenTestCase):
    def test_exports_include_direct_and_usenet(self):
        self.assertIn("easynews", get_direct())
        self.assertIn("newznab", get_usenet())

    def test_helpers_url_hash_and_xml_parsing(self):
        self.assertEqual("", newznab._normalize_api_url(""))
        self.assertEqual("https://api.nzbgeek.info/api", newznab._normalize_api_url("api.nzbgeek.info"))
        self.assertEqual("http://192.168.1.10:5076/api", newznab._normalize_api_url("http://192.168.1.10:5076/api/"))
        self.assertEqual("1375666", newznab._strip_imdb_prefix("tt1375666"))
        self.assertEqual("", newznab._strip_imdb_prefix(""))

        url_a = "https://api.nzbgeek.info/api?t=get&id=1001&apikey=SECRET1"
        url_b = "https://API.NZBGEEK.INFO/api?id=1001&t=get&apikey=SECRET2"
        self.assertEqual(newznab._compute_nzb_hash(url_a), newznab._compute_nzb_hash(url_b))
        self.assertEqual(newznab._compute_nzb_hash(url_a), TorBox.compute_usenet_hash(url_a))

        self.assertEqual([], newznab._parse_newznab_xml(""))
        self.assertEqual([], newznab._parse_newznab_xml("<broken>"))
        parsed = newznab._parse_newznab_xml(MOVIE_RSS_XML)
        self.assertEqual(3, len(parsed))
        self.assertFalse(parsed[0]["password"])
        self.assertTrue(parsed[1]["password"])
        self.assertEqual(125, parsed[0]["grabs"])

    def test_multi_slot_movie_and_episode_scraping(self):
        settings = {
            "newznab1.enabled": True,
            "newznab1.name": "NZBGeek",
            "newznab1.url": "https://api.nzbgeek.info",
            "newznab1.apikey": "SECRET1",
            "newznab2.enabled": True,
            "newznab2.name": "NZBHydra2",
            "newznab2.url": "http://192.168.1.10:5076/api",
            "newznab2.apikey": "HYDRAKEY",
        }

        def fake_get_setting(key):
            return settings.get(key, False if key.endswith(".enabled") else "")

        def fake_requests_get(url, params=None, timeout=15):
            if "nzbgeek" in url:
                if params.get("t") == "movie":
                    return Mock(status_code=200, text=MOVIE_RSS_XML)
                if params.get("ep"):
                    return Mock(status_code=200, text=EPISODE_RSS_XML)
                return Mock(status_code=200, text=SEASON_PACK_RSS_XML)
            return Mock(status_code=200, text=MOVIE_RSS_SLOT2_XML)

        with patch.object(common, "get_setting", side_effect=fake_get_setting), patch(
            "requests.get", side_effect=fake_requests_get
        ):
            provider = newznab.sources()
            simple_movie = {"title": "Inception", "year": "2010", "imdb_id": "tt1375666", "aliases": []}
            movie_results = provider.movie("Inception", "2010", "tt1375666", simple_movie, {})
            self.assertEqual(2, len(movie_results))
            providers_found = {r["provider_name_override"] for r in movie_results}
            self.assertEqual({"NZBGeek", "NZBHydra2"}, providers_found)

            simple_ep = {
                "show_title": "The Show",
                "episode_title": "Pilot",
                "year": "2022",
                "season_number": "1",
                "episode_number": "2",
                "show_aliases": [],
                "country": "",
                "no_seasons": "2",
                "is_airing": False,
                "tvdb_id": "12345",
                "imdb_id": "tt9999999",
            }
            ep_results = provider.episode(simple_ep, {})
            packages = {r["package"] for r in ep_results}
            self.assertEqual({"single", "season"}, packages)

    def test_preemptive_cancellation_and_network_errors(self):
        settings = {
            "newznab1.enabled": True,
            "newznab1.name": "NZBGeek",
            "newznab1.url": "https://api.nzbgeek.info",
            "newznab1.apikey": "SECRET1",
        }
        with patch.object(common, "get_setting", side_effect=lambda k: settings.get(k, "")):
            with patch("requests.get", side_effect=PreemptiveCancellation("stop")):
                self.assertEqual([], newznab.sources().movie("Inception", "2010"))
            with patch("requests.get", side_effect=requests.exceptions.Timeout("timeout")):
                self.assertEqual([], newznab.sources().movie("Inception", "2010"))

    def test_easynews_direct_regression(self):
        with patch.object(common, "get_setting", side_effect=lambda k: "u" if "user" in k else "p"), patch(
            "requests.get",
            return_value=Mock(
                json=lambda: {
                    "downURL": "https://members.easynews.com/dl",
                    "dlFarm": "farm1",
                    "dlPort": "443",
                    "data": [
                        {
                            "0": "hash1",
                            "4": "1.5 GB",
                            "10": "Inception 2010 1080p",
                            "11": ".mkv",
                            "type": "VIDEO",
                            "alangs": ["eng"],
                            "slangs": ["eng"],
                        }
                    ],
                }
            ),
        ):
            en = easynews.sources()
            res = en.movie("Inception", "2010", "tt1375666", {"title": "Inception", "year": "2010", "aliases": []}, {})
            self.assertEqual(1, len(res))
            self.assertEqual("easynews", res[0]["scraper"])

    def test_easynews_timeout_http_and_json_errors_handled_cleanly(self):
        simple_movie = {"title": "Inception", "year": "2010", "aliases": []}
        simple_ep = {
            "show_title": "The Show",
            "season_number": "1",
            "episode_number": "2",
            "absolute_number": "",
            "isanime": False,
        }

        with patch.object(common, "get_setting", side_effect=lambda k: "u" if "user" in k else "p"):
            with patch("requests.get", side_effect=requests.exceptions.ReadTimeout("read timed out")) as mock_get, patch.object(
                common, "log"
            ) as mock_log:
                self.assertEqual([], easynews.sources().movie("Inception", "2010", "tt1375666", simple_movie, {}))
                self.assertEqual(1, mock_get.call_count)
                self.assertTrue(
                    any(
                        call.args[1] == "warning" and "request failed" in call.args[0]
                        for call in mock_log.call_args_list
                    )
                )

            with patch("requests.get", side_effect=requests.exceptions.ReadTimeout("read timed out")) as mock_get, patch.object(
                common, "log"
            ) as mock_log:
                self.assertEqual([], easynews.sources().episode(simple_ep, {}))
                self.assertEqual(1, mock_get.call_count)
                self.assertTrue(
                    any(
                        call.args[1] == "warning" and "request failed" in call.args[0]
                        for call in mock_log.call_args_list
                    )
                )

            http_err_resp = Mock()
            http_err_resp.raise_for_status.side_effect = requests.exceptions.HTTPError("502 Bad Gateway")
            with patch("requests.get", return_value=http_err_resp) as mock_get:
                self.assertEqual([], easynews.sources().movie("Inception", "2010", "tt1375666", simple_movie, {}))
                self.assertEqual(1, mock_get.call_count)

            bad_json_resp = Mock()
            bad_json_resp.json.side_effect = ValueError("No JSON")
            with patch("requests.get", return_value=bad_json_resp) as mock_get:
                self.assertEqual([], easynews.sources().movie("Inception", "2010", "tt1375666", simple_movie, {}))
                self.assertEqual(1, mock_get.call_count)

            with patch("requests.get", side_effect=PreemptiveCancellation("stop")), patch.object(
                common, "log"
            ) as mock_log:
                self.assertEqual([], easynews.sources().movie("Inception", "2010", "tt1375666", simple_movie, {}))
                self.assertFalse(any(call.args[1] == "warning" for call in mock_log.call_args_list))


class ReleasePackagingAndSerenIntegrationTest(SerenTestCase):
    def setUp(self):
        super().setUp()
        self._saved_modules = set(sys.modules.keys())

    def tearDown(self):
        for mod_name in list(sys.modules.keys()):
            if mod_name not in self._saved_modules and (
                mod_name == "providers"
                or mod_name.startswith("providers.")
                or mod_name == "providerModules"
                or mod_name.startswith("providerModules.")
            ):
                sys.modules.pop(mod_name, None)
        super().tearDown()

    def test_build_zip_cleanliness_and_seren_end_to_end_install_and_scrape(self):
        with tempfile.TemporaryDirectory() as tmp_dir:
            versioned_zip, unversioned_zip = build_zip.build_zip(output_dir=tmp_dir)
            self.assertTrue(os.path.isfile(versioned_zip))
            self.assertTrue(os.path.isfile(unversioned_zip))
            self.assertTrue(versioned_zip.endswith("a4kNewsgroups-2.0.0.zip"))

            with zipfile.ZipFile(versioned_zip, "r") as zf:
                names = zf.namelist()
                self.assertEqual("a4kNewsgroups/", names[0])
                meta = json.loads(zf.read("a4kNewsgroups/meta.json").decode("utf-8"))
                self.assertEqual("2.0.0", meta["version"])
                self.assertEqual(
                    "https://github.com/SerenKodi/a4kNewsgroups/releases/latest/download/",
                    meta["update_directory"],
                )
                forbidden_tokens = (
                    "tests/",
                    ".github/",
                    "build_zip.py",
                    ".gitignore",
                    "__pycache__",
                    ".pyc",
                    ".pyo",
                    ".pytest_cache",
                    "pyproject.toml",
                )
                for entry in names:
                    for forbidden in forbidden_tokens:
                        self.assertNotIn(forbidden, entry, f"Forbidden file leaked into release artifact: {entry}")

            # Install the actual built release artifact into Seren's ProviderInstallManager
            with open(versioned_zip, "rb") as f:
                zip_bytes = f.read()

            # Ensure Seren loads the installed userdata 'providers' package instead of REPO_ROOT/providers
            orig_sys_path = list(sys.path)
            saved_mods = {
                k: sys.modules.pop(k)
                for k in list(sys.modules.keys())
                if k == "providers" or k.startswith("providers.") or k == "providerModules" or k.startswith("providerModules.")
            }
            sys.path = [p for p in sys.path if os.path.abspath(p) != os.path.abspath(REPO_ROOT)]
            try:
                manager = install_manager.ProviderInstallManager(silent=True)
                mock_zip_resp = MagicMock(ok=True, status_code=200, content=zip_bytes)
                with patch("requests.get", return_value=mock_zip_resp), patch.object(
                    install_manager.xbmc, "executebuiltin"
                ), patch("xbmcgui.Dialog.select", return_value=3):
                    manager.install_package(
                        None,
                        "https://github.com/SerenKodi/a4kNewsgroups/releases/latest/download/a4kNewsgroups-2.0.0.zip",
                    )

                # Configure 2 Newznab slots via Seren's real SettingsManager
                sm = SettingsManager()
                sm.set_setting("a4kNewsgroups", "newznab1.enabled", True)
                sm.set_setting("a4kNewsgroups", "newznab1.name", "NZBGeek")
                sm.set_setting("a4kNewsgroups", "newznab1.url", "https://api.nzbgeek.info")
                sm.set_setting("a4kNewsgroups", "newznab1.apikey", "SECRET1")
                sm.set_setting("a4kNewsgroups", "newznab2.enabled", True)
                sm.set_setting("a4kNewsgroups", "newznab2.name", "NZBHydra2")
                sm.set_setting("a4kNewsgroups", "newznab2.url", "http://192.168.1.10:5076/api")
                sm.set_setting("a4kNewsgroups", "newznab2.apikey", "HYDRAKEY")

                # Scrape via Seren with Premiumize Usenet enabled -> lands in uncached
                self.global_helper.set_globals(
                    kodi_settings={
                        "premiumize.enabled": "true",
                        "premiumize.token": "pm_tok",
                        "premiumize.usenet": "true",
                        "premiumize.cloudInspection": "false",
                        "torbox.enabled": "false",
                        "offcloud.enabled": "false",
                        "general.torrentCache": "false",
                        "general.timeout": "10",
                    }
                )
                movie_meta = {
                    "trakt_id": 1001,
                    "info": {
                        "mediatype": "movie",
                        "title": "Inception",
                        "originaltitle": "Inception",
                        "year": "2010",
                        "imdb_id": "tt1375666",
                    },
                }

                def fake_http(url, params=None, headers=None, timeout=15):
                    if "nzbgeek" in url:
                        return Mock(status_code=200, text=MOVIE_RSS_XML)
                    if "192.168.1.10" in url:
                        return Mock(status_code=200, text=MOVIE_RSS_SLOT2_XML)
                    return Mock(status_code=200, text='{"d": [{"y": 2010}]}', json=lambda: {"data": []})

                with patch("requests.get", side_effect=fake_http):
                    uncached, playable, _ = getSources.Sources(movie_meta, silent=True).get_sources()

                self.assertEqual(0, len(playable))
                self.assertEqual(2, len(uncached))
                self.assertEqual({"NZBGeek", "NZBHydra2"}, {s["provider"] for s in uncached})
                self.assertTrue(all(s["type"] == "usenet" for s in uncached))
            finally:
                sys.path = orig_sys_path
                for k in list(sys.modules.keys()):
                    if k == "providers" or k.startswith("providers.") or k == "providerModules" or k.startswith("providerModules."):
                        sys.modules.pop(k, None)
                sys.modules.update(saved_mods)


if __name__ == "__main__":
    unittest.main()
