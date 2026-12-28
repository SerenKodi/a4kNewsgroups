# -*- coding: utf-8 -*-
import hashlib
import re
import time
import xml.etree.ElementTree as ET
from urllib import parse

import requests

from providerModules.a4kNewsgroups import common
from resources.lib.common import source_utils
from resources.lib.common.thread_pool import ThreadPool
from resources.lib.modules.exceptions import PreemptiveCancellation

NEWZNAB_SLOT_COUNT = 5
SECRET_QUERY_KEYS = frozenset({"apikey", "api_key", "key", "r", "passkey", "token"})
_EXCLUSIONS = ("soundtrack", "sample", "trailer", "extras only", " ost ")


def _normalize_api_url(raw_url):
    url = (raw_url or "").strip().rstrip("/")
    if not url:
        return ""
    parsed = parse.urlparse(url)
    if not parsed.scheme:
        url = f"https://{url}"
        parsed = parse.urlparse(url)
    if not parsed.path or parsed.path == "/":
        return f"{url}/api"
    return url


def _compute_nzb_hash(nzb_url):
    parsed = parse.urlparse((nzb_url or "").strip())
    filtered_query = [
        (k, v)
        for k, v in parse.parse_qsl(parsed.query, keep_blank_values=False)
        if k.lower() not in SECRET_QUERY_KEYS
    ]
    normalized = parse.urlunparse(
        (
            parsed.scheme.lower(),
            parsed.netloc.lower(),
            parsed.path,
            "",
            parse.urlencode(sorted(filtered_query)),
            "",
        )
    )
    return hashlib.md5(normalized.encode("utf-8")).hexdigest().lower()


def _strip_imdb_prefix(imdb_id):
    if not imdb_id:
        return ""
    return re.sub(r"^tt", "", str(imdb_id).strip(), flags=re.I)


def _parse_newznab_xml(xml_text):
    if not xml_text:
        return []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as err:
        common.log(f"a4kNewsgroups.newznab: XML parse error - {err}", "warning")
        return []

    items = []
    for item_el in root.findall(".//item"):
        title = (item_el.findtext("title") or "").strip()
        enclosure = item_el.find("enclosure")
        nzb_url = ""
        size_bytes = 0
        if enclosure is not None:
            nzb_url = (enclosure.attrib.get("url") or "").strip()
            try:
                size_bytes = int(float(enclosure.attrib.get("length") or 0))
            except (ValueError, TypeError):
                size_bytes = 0
        if not nzb_url:
            nzb_url = (item_el.findtext("link") or "").strip()

        attrs = {}
        for child in item_el:
            tag = child.tag.lower()
            if tag == "attr" or tag.endswith("}attr"):
                attr_name = (child.attrib.get("name") or "").strip().lower()
                if attr_name:
                    attrs[attr_name] = child.attrib.get("value", "")

        if size_bytes <= 0 and "size" in attrs:
            try:
                size_bytes = int(float(attrs["size"]))
            except (ValueError, TypeError):
                size_bytes = 0

        password_flag = str(attrs.get("password", "0")).strip().lower()
        is_passworded = password_flag in ("1", "true", "yes")

        try:
            grabs = max(0, int(float(attrs.get("grabs", 0) or 0)))
        except (ValueError, TypeError):
            grabs = 0

        if title and nzb_url:
            items.append(
                {
                    "title": title,
                    "nzb_url": nzb_url,
                    "size_mb": int(round(size_bytes / (1024.0 * 1024.0))) if size_bytes > 0 else 0,
                    "password": is_passworded,
                    "grabs": grabs,
                }
            )
    return items


class sources:
    def __init__(self):
        self.language = ["en"]
        self.start_time = 0
        self._canceled = False

    def cancel_operations(self):
        self._canceled = True

    @staticmethod
    def _get_enabled_slots():
        slots = []
        for idx in range(1, NEWZNAB_SLOT_COUNT + 1):
            enabled = common.get_setting(f"newznab{idx}.enabled")
            url = _normalize_api_url(common.get_setting(f"newznab{idx}.url"))
            apikey = (common.get_setting(f"newznab{idx}.apikey") or "").strip()
            name = (common.get_setting(f"newznab{idx}.name") or f"Newznab {idx}").strip()
            if enabled and url and apikey:
                slots.append({"slot": idx, "name": name, "url": url, "apikey": apikey})
        return slots

    def _query_slot(self, slot, params):
        if self._canceled:
            return []
        req_params = dict(params)
        req_params["apikey"] = slot["apikey"]
        req_params["extended"] = "1"
        try:
            response = requests.get(slot["url"], params=req_params, timeout=15)
        except PreemptiveCancellation:
            self._canceled = True
            return []
        except requests.exceptions.RequestException as err:
            common.log(f"a4kNewsgroups.newznab ({slot['name']}): request failed - {err}", "warning")
            return []

        if response.status_code != 200:
            common.log(
                f"a4kNewsgroups.newznab ({slot['name']}): HTTP {response.status_code}",
                "warning",
            )
            return []
        return _parse_newznab_xml(response.text)

    @staticmethod
    def _is_excluded(release_title):
        cleaned = f" {source_utils.clean_title(release_title)} "
        return any(token in cleaned for token in _EXCLUSIONS)

    def _build_source(self, item, slot, package="single"):
        title = item["title"]
        nzb_url = item["nzb_url"]
        return {
            "scraper": f"newznab{slot['slot']}",
            "provider_name_override": slot["name"],
            "release_title": title,
            "nzb_url": nzb_url,
            "url": nzb_url,
            "hash": _compute_nzb_hash(nzb_url),
            "size": item["size_mb"],
            "quality": source_utils.get_quality(title),
            "info": source_utils.get_info(title),
            "package": package,
            "grabs": item["grabs"],
        }

    def _search_movie_slot(self, slot, title, year, imdb, simple_info):
        raw_items = []
        imdb_digits = _strip_imdb_prefix(imdb or simple_info.get("imdb_id"))
        if imdb_digits:
            raw_items = self._query_slot(slot, {"t": "movie", "imdbid": imdb_digits})
        if not raw_items and not self._canceled:
            query = f"{source_utils.clean_title(title)} {year}".strip()
            raw_items = self._query_slot(slot, {"t": "movie", "q": query})

        results = []
        seen_hashes = set()
        for item in raw_items:
            if item["password"] or self._is_excluded(item["title"]):
                continue
            cleaned = source_utils.clean_title(item["title"])
            if not source_utils.filter_movie_title(None, cleaned, title, simple_info):
                continue
            source = self._build_source(item, slot, package="single")
            if source["hash"] not in seen_hashes:
                seen_hashes.add(source["hash"])
                results.append(source)
        return results

    def _search_episode_slot(self, slot, simple_info):
        season = str(simple_info.get("season_number") or "").strip()
        episode = str(simple_info.get("episode_number") or "").strip()
        tvdb_id = str(simple_info.get("tvdb_id") or "").strip()
        imdb_digits = _strip_imdb_prefix(simple_info.get("imdb_id"))
        show_title = source_utils.clean_title(simple_info.get("show_title") or "")

        raw_single = []
        if tvdb_id:
            raw_single = self._query_slot(slot, {"t": "tvsearch", "tvdbid": tvdb_id, "season": season, "ep": episode})
        if not raw_single and imdb_digits and not self._canceled:
            raw_single = self._query_slot(
                slot, {"t": "tvsearch", "imdbid": imdb_digits, "season": season, "ep": episode}
            )
        if not raw_single and show_title and not self._canceled:
            query = f"{show_title} S{season.zfill(2)}E{episode.zfill(2)}"
            raw_single = self._query_slot(slot, {"t": "tvsearch", "q": query})

        raw_packs = []
        if not self._canceled and not simple_info.get("is_airing"):
            if tvdb_id:
                raw_packs = self._query_slot(slot, {"t": "tvsearch", "tvdbid": tvdb_id, "season": season})
            elif imdb_digits:
                raw_packs = self._query_slot(slot, {"t": "tvsearch", "imdbid": imdb_digits, "season": season})

        episode_filter = source_utils.get_filter_single_episode_fn(simple_info)
        season_filter = source_utils.get_filter_season_pack_fn(simple_info)
        show_filter = source_utils.get_filter_show_pack_fn(simple_info)

        results = []
        seen_hashes = set()

        def _ingest(items, allow_packs=False):
            for item in items:
                if item["password"] or self._is_excluded(item["title"]):
                    continue
                cleaned = source_utils.clean_title(item["title"])
                package = None
                if episode_filter(cleaned):
                    package = "single"
                elif allow_packs and season_filter(cleaned):
                    package = "season"
                elif allow_packs and show_filter(cleaned):
                    package = "show"
                if not package:
                    continue
                source = self._build_source(item, slot, package=package)
                if source["hash"] not in seen_hashes:
                    seen_hashes.add(source["hash"])
                    results.append(source)

        _ingest(raw_single, allow_packs=False)
        _ingest(raw_packs, allow_packs=True)
        return results

    def _run_across_slots(self, worker_fn, *args):
        slots = self._get_enabled_slots()
        if not slots:
            return []
        if len(slots) == 1:
            return worker_fn(slots[0], *args)

        all_results = []
        with ThreadPool() as pool:
            for slot in slots:
                pool.put(worker_fn, slot, *args)
            for batch in pool.as_completed():
                if batch:
                    all_results.extend(batch)
        return all_results

    def movie(self, title, year, imdb=None, simple_info=None, info=None):
        self.start_time = time.time()
        simple_info = simple_info or {"title": title, "year": year, "imdb_id": imdb or "", "aliases": []}
        try:
            results = self._run_across_slots(self._search_movie_slot, title, year, imdb, simple_info)
            common.log(
                f"a4kNewsgroups.movie.newznab: {len(results)} results in "
                f"{int((time.time() - self.start_time) * 1000)} ms",
                "info",
            )
            return results
        except PreemptiveCancellation:
            common.log("a4kNewsgroups.movie.newznab: cancellation requested", "info")
            return []

    def episode(self, simple_info, info):
        self.start_time = time.time()
        try:
            results = self._run_across_slots(self._search_episode_slot, simple_info)
            common.log(
                f"a4kNewsgroups.episode.newznab: {len(results)} results in "
                f"{int((time.time() - self.start_time) * 1000)} ms",
                "info",
            )
            return results
        except PreemptiveCancellation:
            common.log("a4kNewsgroups.episode.newznab: cancellation requested", "info")
            return []
