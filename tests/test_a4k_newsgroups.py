import concurrent.futures
import json
import os
import re
import sys
import tempfile
import types
import unittest
import zipfile
from unittest.mock import MagicMock
from unittest.mock import Mock
from unittest.mock import patch

import requests

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)


def _install_standalone_stubs():
    """Install lightweight Kodi and Seren stubs so tests run standalone in CI."""
    if "xbmc" not in sys.modules:
        xbmc_mod = types.ModuleType("xbmc")

        class _Keyboard:
            def __init__(self, default="", heading=""):
                self._text = default
                self._heading = heading
                self._confirmed = True

            def doModal(self):
                pass

            def isConfirmed(self):
                return self._confirmed

            def getText(self):
                return self._text

        xbmc_mod.Keyboard = _Keyboard
        sys.modules["xbmc"] = xbmc_mod

    if "xbmcgui" not in sys.modules:
        xbmcgui_mod = types.ModuleType("xbmcgui")

        class _Dialog:
            def ok(self, heading, message):
                return True

            def select(self, heading, options):
                return -1

        class _ListItem:
            def __init__(self, label="", path="", offscreen=False):
                self.label = label
                self.path = path
                self.offscreen = offscreen
                self.content_lookup = True
                self.properties = {}

            def setContentLookup(self, enabled):
                self.content_lookup = enabled

            def setProperty(self, key, value):
                self.properties[key] = value

            def getProperty(self, key):
                return self.properties.get(key, "")

        xbmcgui_mod.Dialog = _Dialog
        xbmcgui_mod.ListItem = _ListItem
        sys.modules["xbmcgui"] = xbmcgui_mod

    if "resources" not in sys.modules:
        for pkg in (
            "resources",
            "resources.lib",
            "resources.lib.common",
            "resources.lib.modules",
        ):
            mod = types.ModuleType(pkg)
            mod.__path__ = []
            sys.modules[pkg] = mod

        exceptions_mod = types.ModuleType("resources.lib.modules.exceptions")

        class PreemptiveCancellation(Exception):
            pass

        exceptions_mod.PreemptiveCancellation = PreemptiveCancellation
        sys.modules["resources.lib.modules.exceptions"] = exceptions_mod

        globals_mod = types.ModuleType("resources.lib.modules.globals")

        class _Globals:
            def log(self, msg, level="info"):
                pass

        globals_mod.g = _Globals()
        sys.modules["resources.lib.modules.globals"] = globals_mod

        provider_tools_mod = types.ModuleType("resources.lib.common.provider_tools")
        _settings_store = {}

        def _get_setting(package_name, setting_id):
            return _settings_store.get((package_name, setting_id), "")

        def _set_setting(package_name, setting_id, value):
            _settings_store[(package_name, setting_id)] = value

        provider_tools_mod._settings_store = _settings_store
        provider_tools_mod.get_setting = _get_setting
        provider_tools_mod.set_setting = _set_setting
        sys.modules["resources.lib.common.provider_tools"] = provider_tools_mod

        thread_pool_mod = types.ModuleType("resources.lib.common.thread_pool")

        class _ThreadPool:
            def __init__(self, max_workers=5):
                self._executor = concurrent.futures.ThreadPoolExecutor(max_workers=max_workers)
                self._futures = []

            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc_val, exc_tb):
                self._executor.shutdown(wait=True)

            def put(self, fn, *args, **kwargs):
                self._futures.append(self._executor.submit(fn, *args, **kwargs))

            def as_completed(self):
                for fut in concurrent.futures.as_completed(self._futures):
                    yield fut.result()

        thread_pool_mod.ThreadPool = _ThreadPool
        sys.modules["resources.lib.common.thread_pool"] = thread_pool_mod

        source_utils_mod = types.ModuleType("resources.lib.common.source_utils")

        def clean_title(title):
            if not title:
                return ""
            cleaned = re.sub(r"[^a-zA-Z0-9]+", " ", str(title)).strip().lower()
            return re.sub(r"\s+", " ", cleaned)

        def get_quality(title):
            low = (title or "").lower()
            if "2160p" in low or "4k" in low:
                return "4K"
            if "1080p" in low:
                return "1080p"
            if "720p" in low:
                return "720p"
            return "SD"

        def get_info(title):
            low = (title or "").lower()
            tags = set()
            if "x265" in low or "hevc" in low:
                tags.add("HEVC")
            if "x264" in low:
                tags.add("AVC")
            if "bluray" in low:
                tags.add("BLURAY")
            return tags

        def de_string_size(size_str):
            match = re.match(r"^\s*([\d.]+)\s*(gb|mb|kb|tb)?", str(size_str or ""), re.I)
            if not match:
                return 0
            val = float(match.group(1))
            unit = (match.group(2) or "mb").lower()
            multipliers = {"kb": 1 / 1024.0, "mb": 1.0, "gb": 1024.0, "tb": 1024.0 * 1024.0}
            return int(round(val * multipliers.get(unit, 1.0)))

        def remove_from_title(title, target):
            if not target:
                return title
            return re.sub(rf"\b{re.escape(str(target))}\b", "", title, flags=re.I).strip()

        def remove_country(title, country):
            return remove_from_title(title, country)

        def filter_movie_title(release_title, cleaned, title, simple_info):
            target = clean_title(title)
            year = str(simple_info.get("year") or "")
            return target in cleaned and (not year or year in cleaned)

        def get_filter_single_episode_fn(simple_info):
            show = clean_title(simple_info.get("show_title") or "")
            s = int(simple_info.get("season_number") or 0)
            e = int(simple_info.get("episode_number") or 0)
            pat = re.compile(rf"\bs0*{s}e0*{e}\b", re.I)
            return lambda cleaned: show in cleaned and bool(pat.search(cleaned))

        def get_filter_season_pack_fn(simple_info):
            show = clean_title(simple_info.get("show_title") or "")
            s = int(simple_info.get("season_number") or 0)
            pat = re.compile(rf"\bseason\s*0*{s}\b|\bs0*{s}\b(?!e\d)", re.I)
            return lambda cleaned: show in cleaned and bool(pat.search(cleaned))

        def get_filter_show_pack_fn(simple_info):
            show = clean_title(simple_info.get("show_title") or "")
            return lambda cleaned: show in cleaned and "complete" in cleaned

        source_utils_mod.clean_title = clean_title
        source_utils_mod.get_quality = get_quality
        source_utils_mod.get_info = get_info
        source_utils_mod.de_string_size = de_string_size
        source_utils_mod.remove_from_title = remove_from_title
        source_utils_mod.remove_country = remove_country
        source_utils_mod.filter_movie_title = filter_movie_title
        source_utils_mod.get_filter_single_episode_fn = get_filter_single_episode_fn
        source_utils_mod.get_filter_season_pack_fn = get_filter_season_pack_fn
        source_utils_mod.get_filter_show_pack_fn = get_filter_show_pack_fn
        sys.modules["resources.lib.common.source_utils"] = source_utils_mod


_install_standalone_stubs()

import build_zip  # noqa: E402
from providerModules.a4kNewsgroups import common  # noqa: E402
from providers.a4kNewsgroups.en import get_direct  # noqa: E402
from providers.a4kNewsgroups.en import get_usenet  # noqa: E402
from providers.a4kNewsgroups.en.direct import easynews  # noqa: E402
from providers.a4kNewsgroups.en.usenet import newznab  # noqa: E402
from resources.lib.modules.exceptions import PreemptiveCancellation  # noqa: E402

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


class CommonAndExportsTest(unittest.TestCase):
    def test_exports_include_direct_and_usenet(self):
        self.assertIn("easynews", get_direct())
        self.assertIn("newznab", get_usenet())

    def test_common_settings_and_purge_credentials(self):
        common.set_setting("easynews.username", "alice")
        common.set_setting("easynews.password", "secret")
        self.assertEqual("alice", common.get_setting("easynews.username"))
        common.purge_credentials()
        self.assertEqual("", common.get_setting("easynews.username"))
        self.assertEqual("", common.get_setting("easynews.password"))


class NewznabUnitTest(unittest.TestCase):
    def test_helpers_url_hash_and_xml_parsing(self):
        self.assertEqual("", newznab._normalize_api_url(""))
        self.assertEqual("https://api.nzbgeek.info/api", newznab._normalize_api_url("api.nzbgeek.info"))
        self.assertEqual("http://192.168.1.10:5076/api", newznab._normalize_api_url("http://192.168.1.10:5076/api/"))
        self.assertEqual("1375666", newznab._strip_imdb_prefix("tt1375666"))
        self.assertEqual("", newznab._strip_imdb_prefix(""))

        url_a = "https://api.nzbgeek.info/api?t=get&id=1001&apikey=SECRET1"
        url_b = "https://API.NZBGEEK.INFO/api?id=1001&t=get&apikey=SECRET2"
        self.assertEqual(newznab._compute_nzb_hash(url_a), newznab._compute_nzb_hash(url_b))
        self.assertEqual(32, len(newznab._compute_nzb_hash(url_a)))

        self.assertEqual([], newznab._parse_newznab_xml(""))
        self.assertEqual([], newznab._parse_newznab_xml("<broken>"))
        parsed = newznab._parse_newznab_xml(MOVIE_RSS_XML)
        self.assertEqual(3, len(parsed))
        self.assertFalse(parsed[0]["password"])
        self.assertTrue(parsed[1]["password"])
        self.assertEqual(125, parsed[0]["grabs"])

        parsed_link = newznab._parse_newznab_xml(MOVIE_RSS_SLOT2_XML)
        self.assertEqual(1, len(parsed_link))
        self.assertEqual(8192, parsed_link[0]["size_mb"])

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

    def test_preemptive_cancellation_http_error_and_network_errors(self):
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
            with patch("requests.get", return_value=Mock(status_code=500, text="")):
                self.assertEqual([], newznab.sources().movie("Inception", "2010"))

        provider = newznab.sources()
        provider.cancel_operations()
        self.assertEqual([], provider._query_slot({"url": "https://x", "apikey": "k", "name": "n"}, {}))


class EasyNewsUnitTest(unittest.TestCase):
    def test_unauthenticated_returns_empty(self):
        with patch.object(common, "get_setting", return_value=""):
            en = easynews.sources()
            self.assertIsNone(en.auth)
            self.assertEqual([], en.movie("Inception", "2010", "tt1375666", {"title": "Inception", "year": "2010"}, {}))

    def test_easynews_movie_episode_and_filters(self):
        payload = {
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
                },
                {
                    "0": "hash2",
                    "4": "1.5 GB",
                    "10": "Inception 2010 1080p",
                    "11": ".mkv",
                    "type": "VIDEO",
                    "virus": True,
                },
                {
                    "0": "hash3",
                    "4": "50 MB",
                    "10": "Inception 2010 sample 1080p",
                    "11": ".mkv",
                    "type": "VIDEO",
                },
            ],
        }
        with patch.object(common, "get_setting", side_effect=lambda k: "u" if "user" in k else "p"), patch(
            "requests.get", return_value=Mock(json=lambda: payload)
        ):
            en = easynews.sources()
            res = en.movie("Inception", "2010", "tt1375666", {"title": "Inception", "year": "2010", "aliases": []}, {})
            self.assertEqual(1, len(res))
            self.assertEqual("easynews", res[0]["scraper"])
            self.assertEqual(1536, res[0]["size"])

            item = en.get_listitem(res[0])
            self.assertEqual("true", item.getProperty("isPlayable"))
            self.assertEqual("false", item.getProperty("isFolder"))

    def test_easynews_episode_title_check(self):
        ep_info = {
            "show_title": "The Show",
            "show_aliases": ["Show Alias"],
            "year": "2022",
            "country": "US",
            "season_number": "1",
            "episode_number": "2",
        }
        self.assertTrue(easynews.sources.title_check("The.Show.S01E02.1080p.WEB-DL", ep_info))
        self.assertTrue(easynews.sources.title_check("Show.Alias.1x02.720p", ep_info))
        self.assertFalse(easynews.sources.title_check("The.Show.S01E03.1080p", ep_info))
        self.assertFalse(easynews.sources.title_check("Other.Show.S01E02.1080p", ep_info))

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


class ConfigureSetupTest(unittest.TestCase):
    def test_configure_skips_when_already_configured_and_runs_slot1(self):
        with patch("xbmcgui.Dialog.select", return_value=3):
            from providers.a4kNewsgroups import configure

        # Already configured -> skips dialog
        with patch.object(common, "get_setting", side_effect=lambda k: "val" if k.startswith("easynews.") else ""), patch(
            "xbmcgui.Dialog.select"
        ) as mock_select:
            configure.run_setup()
            mock_select.assert_not_called()

        # Unconfigured -> select slot 1 -> sets name/url/apikey and enables slot 1
        store = {}
        kb_values = iter(["NZBGeek", "https://api.nzbgeek.info", "KEY123"])

        class _FakeKeyboard:
            def __init__(self, default="", heading=""):
                self._val = next(kb_values)

            def doModal(self):
                pass

            def isConfirmed(self):
                return True

            def getText(self):
                return self._val

        with patch.object(common, "get_setting", side_effect=lambda k: store.get(k, "")), patch.object(
            common, "set_setting", side_effect=lambda k, v: store.__setitem__(k, v)
        ), patch("xbmcgui.Dialog.select", return_value=0), patch("xbmc.Keyboard", _FakeKeyboard):
            configure.run_setup()

        self.assertEqual("NZBGeek", store["newznab1.name"])
        self.assertEqual("https://api.nzbgeek.info", store["newznab1.url"])
        self.assertEqual("KEY123", store["newznab1.apikey"])
        self.assertTrue(store["newznab1.enabled"])


class ReleasePackagingAndMetaTest(unittest.TestCase):
    def test_meta_json_schema_and_build_zip_cleanliness(self):
        with open(os.path.join(REPO_ROOT, "meta.json"), encoding="utf-8") as f:
            meta = json.load(f)

        self.assertEqual("a4kNewsgroups", meta["name"])
        self.assertEqual("2.0.1", meta["version"])
        self.assertEqual("configure.py", meta["setup_extension"])
        self.assertEqual(22, len(meta["settings"]))
        for setting in meta["settings"]:
            self.assertIn("id", setting)
            self.assertIn(setting["type"], {"str", "bool", "int"})
            self.assertIn("label", setting)

        with tempfile.TemporaryDirectory() as tmp_dir:
            versioned_zip, unversioned_zip = build_zip.build_zip(output_dir=tmp_dir)
            self.assertTrue(os.path.isfile(versioned_zip))
            self.assertTrue(os.path.isfile(unversioned_zip))
            self.assertTrue(versioned_zip.endswith("a4kNewsgroups-2.0.1.zip"))

            with zipfile.ZipFile(versioned_zip, "r") as zf:
                names = zf.namelist()
                self.assertEqual("a4kNewsgroups/", names[0])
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


if __name__ == "__main__":
    unittest.main()
