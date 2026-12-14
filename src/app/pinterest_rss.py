from __future__ import annotations

import json
import logging
import os
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import date, datetime, time, timezone
from email.utils import format_datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from .pinterest_seo import US_PINTEREST_BOARDS

LOG = logging.getLogger(__name__)

PUBLIC_BASE_URL = "https://health-ptg.pages.dev"
DEFAULT_RSS_MIN_DATE = "2026-12-04"
DEFAULT_MAX_ITEMS = 50
DEFAULT_SITE_TITLE = "Practical US Health Notes"

MEDIA_NS = "http://search.yahoo.com/mrss/"
ATOM_NS = "http://www.w3.org/2005/Atom"

ET.register_namespace("media", MEDIA_NS)
ET.register_namespace("atom", ATOM_NS)

_DATE_FILE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})_pins\.json$")
_BOARD_TO_TAG: dict[str, str] = {
    board.strip().lower(): tag for tag, board in US_PINTEREST_BOARDS.items()
}


@dataclass(frozen=True)
class RssConfig:
    min_date: str = DEFAULT_RSS_MIN_DATE
    max_items: int = DEFAULT_MAX_ITEMS
    excluded_dates: tuple[str, ...] = ()
    excluded_slugs: tuple[str, ...] = ()
    excluded_links: tuple[str, ...] = ()
    excluded_media_urls: tuple[str, ...] = ()


def _normalize_url(url: str) -> str:
    return (url or "").strip()


def _strip_query_and_fragment(url: str) -> str:
    parsed = urlparse((url or "").strip())
    return parsed._replace(query="", fragment="").geturl().rstrip("/")


def _extract_slug(link: str) -> str:
    parsed = urlparse((link or "").strip())
    qs = parse_qs(parsed.query)
    campaign = (qs.get("utm_campaign") or [""])[0].strip()
    if campaign:
        return campaign
    path = parsed.path.strip("/")
    if path.endswith(".html"):
        path = path[:-5]
    return path.split("/")[-1] if path else ""


def _board_to_tag(board_name: str) -> str:
    key = (board_name or "").strip().lower()
    return _BOARD_TO_TAG.get(key, "health")


def _mime_type_for_url(media_url: str) -> str:
    path = urlparse(media_url).path.lower()
    if path.endswith(".png"):
        return "image/png"
    if path.endswith(".webp"):
        return "image/webp"
    return "image/jpeg"


def _resolve_local_media_size(
    media_url: str,
    docs_dir: Path,
    base_url: str,
) -> tuple[bool, int]:
    """
    Checks if a media URL points to a local file in `docs_dir` and returns
    (exists_or_external, file_size_bytes).
    """
    clean_base = base_url.rstrip("/")
    parsed_media = urlparse(media_url)
    parsed_base = urlparse(clean_base)

    is_local_site = (
        media_url.startswith(f"{clean_base}/")
        or (parsed_media.netloc and parsed_media.netloc == parsed_base.netloc)
        or (not parsed_media.scheme and not parsed_media.netloc)
    )
    if not is_local_site:
        return True, 0

    rel_path = parsed_media.path.lstrip("/")
    if not rel_path:
        return False, 0

    local_file = (docs_dir / rel_path).resolve()
    docs_root = docs_dir.resolve()
    if docs_root not in local_file.parents or not local_file.is_file():
        return False, 0

    return True, local_file.stat().st_size


def _parse_publish_datetime(publish_date_raw: str, fallback_date: str) -> datetime:
    """
    Converts 'YYYY-MM-DDTHH:MM:SS' into a deterministic UTC datetime that stays
    in the past once the day starts (00:HH:MM UTC, capped at current UTC time
    for today) while preserving relative slot ordering across pins.
    """
    date_part = fallback_date
    hour, minute = 0, 0

    raw = (publish_date_raw or "").strip()
    if raw:
        try:
            dt_naive = datetime.fromisoformat(raw.replace("Z", "+00:00"))
            date_part = dt_naive.date().isoformat()
            hour = dt_naive.hour
            minute = dt_naive.minute
        except ValueError:
            pass

    try:
        parsed_day = date.fromisoformat(date_part)
    except ValueError:
        parsed_day = datetime.now(timezone.utc).date()

    # Map slot hours (e.g. 10:00, 15:30, 20:30) -> 00:10:00, 00:15:30, 00:20:30 UTC
    # so pins created in early-morning CI runs are never future-dated.
    slot_minute = min(max(hour, 0), 59)
    slot_second = min(max(minute, 0), 59)
    candidate = datetime.combine(parsed_day, time(0, slot_minute, slot_second), tzinfo=timezone.utc)
    now_utc = datetime.now(timezone.utc)
    if candidate > now_utc:
        return now_utc.replace(microsecond=0)
    return candidate


def load_rss_config(config_path: Path) -> RssConfig:
    env_min_date = os.getenv("PINTEREST_RSS_MIN_DATE", "").strip()
    data: dict[str, Any] = {}
    if config_path.exists():
        try:
            raw = json.loads(config_path.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                data = raw
        except json.JSONDecodeError as exc:
            LOG.warning("Invalid RSS config JSON at %s: %s", config_path, exc)

    min_date = env_min_date or str(data.get("min_date") or DEFAULT_RSS_MIN_DATE).strip()
    max_items_raw = data.get("max_items", DEFAULT_MAX_ITEMS)
    try:
        max_items = max(1, int(max_items_raw))
    except (TypeError, ValueError):
        max_items = DEFAULT_MAX_ITEMS

    def _str_tuple(key: str) -> tuple[str, ...]:
        val = data.get(key, [])
        if not isinstance(val, list):
            return ()
        return tuple(str(item).strip() for item in val if str(item).strip())

    return RssConfig(
        min_date=min_date,
        max_items=max_items,
        excluded_dates=_str_tuple("excluded_dates"),
        excluded_slugs=_str_tuple("excluded_slugs"),
        excluded_links=_str_tuple("excluded_links"),
        excluded_media_urls=_str_tuple("excluded_media_urls"),
    )


def ensure_rss_config(config_path: Path, min_date: str = DEFAULT_RSS_MIN_DATE) -> RssConfig:
    if not config_path.exists():
        config_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "min_date": min_date,
            "max_items": DEFAULT_MAX_ITEMS,
            "excluded_dates": [],
            "excluded_slugs": [],
            "excluded_links": [],
            "excluded_media_urls": [],
        }
        config_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return load_rss_config(config_path)


def collect_rss_items(
    pinterest_dir: Path,
    docs_dir: Path,
    config: RssConfig,
    base_url: str = PUBLIC_BASE_URL,
    verify_media_exists: bool = False,
) -> list[dict[str, Any]]:
    """
    Collects eligible Pinterest pin items from `generated/pinterest/*_pins.json`,
    filtering out everything before `config.min_date` and any manually excluded
    dates, slugs, links, or media URLs so manually published pins are never duplicated.
    """
    if not pinterest_dir.exists():
        return []

    excluded_dates = set(config.excluded_dates)
    excluded_slugs = {s.lower() for s in config.excluded_slugs}
    excluded_links_exact = {_normalize_url(u) for u in config.excluded_links}
    excluded_links_base = {_strip_query_and_fragment(u) for u in config.excluded_links if "?" not in u}
    excluded_media = {_normalize_url(m) for m in config.excluded_media_urls}

    seen_guids: set[str] = set()
    seen_media: set[str] = set()
    collected: list[dict[str, Any]] = []

    pin_files = sorted(pinterest_dir.glob("*_pins.json"), reverse=True)
    for pin_file in pin_files:
        match = _DATE_FILE_RE.match(pin_file.name)
        if not match:
            continue
        file_date = match.group(1)

        if file_date < config.min_date or file_date in excluded_dates:
            continue

        try:
            entries = json.loads(pin_file.read_text(encoding="utf-8"))
        except json.JSONDecodeError as exc:
            LOG.warning("Skipping invalid pin JSON %s: %s", pin_file.name, exc)
            continue

        if not isinstance(entries, list):
            continue

        for entry in entries:
            if not isinstance(entry, dict):
                continue

            title = str(entry.get("Title") or "").strip()
            description = str(entry.get("Description") or "").strip()
            link = _normalize_url(str(entry.get("Link") or ""))
            media_url = _normalize_url(str(entry.get("Media URL") or ""))
            board = str(entry.get("Pinterest board") or "Health & Wellness").strip()
            publish_date_raw = str(entry.get("Publish date") or "").strip()

            if not title or not link or not media_url:
                continue

            item_date = publish_date_raw[:10] if len(publish_date_raw) >= 10 else file_date
            if item_date < config.min_date or item_date in excluded_dates:
                continue

            slug = _extract_slug(link)
            if slug and slug.lower() in excluded_slugs:
                continue

            base_link = _strip_query_and_fragment(link)
            if link in excluded_links_exact or base_link in excluded_links_base:
                continue

            if media_url in excluded_media:
                continue

            media_ok, media_size = _resolve_local_media_size(media_url, docs_dir, base_url)
            if verify_media_exists and not media_ok:
                LOG.warning("Skipping RSS item with missing media file: %s", media_url)
                continue

            guid = link
            if guid in seen_guids or media_url in seen_media:
                continue
            seen_guids.add(guid)
            seen_media.add(media_url)

            pub_dt = _parse_publish_datetime(publish_date_raw, file_date)
            tag = _board_to_tag(board)

            collected.append(
                {
                    "title": title,
                    "description": description or title,
                    "link": link,
                    "guid": guid,
                    "media_url": media_url,
                    "media_type": _mime_type_for_url(media_url),
                    "media_length": media_size,
                    "board": board,
                    "tag": tag,
                    "pub_dt": pub_dt,
                    "pub_date_rfc2822": format_datetime(pub_dt, usegmt=True),
                    "sort_key": (item_date, publish_date_raw, link),
                }
            )

    collected.sort(key=lambda item: item["sort_key"], reverse=True)
    return collected


def build_rss_xml(
    items: list[dict[str, Any]],
    channel_title: str,
    channel_link: str,
    channel_description: str,
    self_feed_url: str,
    max_items: int = DEFAULT_MAX_ITEMS,
    last_build_dt: datetime | None = None,
) -> str:
    """Builds a valid RSS 2.0 XML document with Media RSS and enclosure tags for Pinterest."""
    rss = ET.Element("rss", {"version": "2.0"})
    channel = ET.SubElement(rss, "channel")

    ET.SubElement(channel, "title").text = channel_title
    ET.SubElement(channel, "link").text = channel_link
    ET.SubElement(channel, "description").text = channel_description
    ET.SubElement(channel, "language").text = "en-us"

    build_dt = last_build_dt or (items[0]["pub_dt"] if items else datetime.now(timezone.utc))
    ET.SubElement(channel, "lastBuildDate").text = format_datetime(build_dt, usegmt=True)
    ET.SubElement(channel, "generator").text = "Pin Daily Health Content Engine"

    ET.SubElement(
        channel,
        f"{{{ATOM_NS}}}link",
        {
            "href": self_feed_url,
            "rel": "self",
            "type": "application/rss+xml",
        },
    )

    for entry in items[:max_items]:
        item_el = ET.SubElement(channel, "item")
        ET.SubElement(item_el, "title").text = entry["title"]
        ET.SubElement(item_el, "link").text = entry["link"]
        guid_el = ET.SubElement(item_el, "guid", {"isPermaLink": "false"})
        guid_el.text = entry["guid"]
        ET.SubElement(item_el, "pubDate").text = entry["pub_date_rfc2822"]
        ET.SubElement(item_el, "description").text = entry["description"]
        ET.SubElement(item_el, "category").text = entry["board"]

        ET.SubElement(
            item_el,
            "enclosure",
            {
                "url": entry["media_url"],
                "length": str(entry.get("media_length", 0)),
                "type": entry.get("media_type", "image/png"),
            },
        )
        ET.SubElement(
            item_el,
            f"{{{MEDIA_NS}}}content",
            {
                "url": entry["media_url"],
                "medium": "image",
                "type": entry.get("media_type", "image/png"),
                "width": "1000",
                "height": "1500",
            },
        )

    ET.indent(rss, space="  ")
    xml_bytes = ET.tostring(rss, encoding="utf-8", xml_declaration=True)
    return xml_bytes.decode("utf-8") + "\n"


def generate_pinterest_rss_feeds(
    repo_root: Path,
    base_url: str = PUBLIC_BASE_URL,
    site_title: str = DEFAULT_SITE_TITLE,
    verify_media_exists: bool = False,
) -> dict[str, Any]:
    """
    Generates the global feed (`docs/rss.xml`) and per-board feeds (`docs/rss/<tag>.xml`)
    from `generated/pinterest/*_pins.json`, strictly respecting `rss_config.json`.
    """
    clean_base = (base_url or PUBLIC_BASE_URL).strip().rstrip("/")
    if "github.io" in clean_base.lower() or not clean_base:
        clean_base = PUBLIC_BASE_URL
    clean_site_title = (site_title or "").strip() or DEFAULT_SITE_TITLE

    docs_dir = repo_root / "docs"
    pinterest_dir = repo_root / "generated" / "pinterest"
    config_path = pinterest_dir / "rss_config.json"

    docs_dir.mkdir(parents=True, exist_ok=True)
    rss_dir = docs_dir / "rss"
    rss_dir.mkdir(parents=True, exist_ok=True)

    config = ensure_rss_config(config_path)
    items = collect_rss_items(
        pinterest_dir=pinterest_dir,
        docs_dir=docs_dir,
        config=config,
        base_url=clean_base,
        verify_media_exists=verify_media_exists,
    )

    now_utc = datetime.now(timezone.utc).replace(microsecond=0)

    # 1. Global RSS feed (/rss.xml)
    global_xml = build_rss_xml(
        items=items,
        channel_title=f"{clean_site_title} — Pinterest Pins Feed",
        channel_link=f"{clean_base}/",
        channel_description=f"Automated Pinterest RSS feed for {clean_site_title} (pins from {config.min_date} onward).",
        self_feed_url=f"{clean_base}/rss.xml",
        max_items=config.max_items,
        last_build_dt=items[0]["pub_dt"] if items else now_utc,
    )
    global_rss_path = docs_dir / "rss.xml"
    global_rss_path.write_text(global_xml, encoding="utf-8")

    # 2. Per-board RSS feeds (/rss/<tag>.xml)
    board_feeds: dict[str, int] = {}
    for tag, board_name in US_PINTEREST_BOARDS.items():
        tag_items = [item for item in items if item["tag"] == tag]
        tag_xml = build_rss_xml(
            items=tag_items,
            channel_title=f"{clean_site_title} — {board_name}",
            channel_link=f"{clean_base}/tag/{tag}",
            channel_description=f"Pinterest RSS feed for board '{board_name}' on {clean_site_title}.",
            self_feed_url=f"{clean_base}/rss/{tag}.xml",
            max_items=config.max_items,
            last_build_dt=tag_items[0]["pub_dt"] if tag_items else now_utc,
        )
        (rss_dir / f"{tag}.xml").write_text(tag_xml, encoding="utf-8")
        board_feeds[tag] = min(len(tag_items), config.max_items)

    LOG.info(
        "[PinterestRSS] Feeds atualizados: rss.xml (%d itens) + %d feeds por pasta (min_date=%s)",
        min(len(items), config.max_items),
        len(board_feeds),
        config.min_date,
    )

    return {
        "global_feed": str(global_rss_path),
        "global_count": min(len(items), config.max_items),
        "board_feeds": board_feeds,
        "min_date": config.min_date,
    }


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s - %(message)s")
    repo_root = Path(__file__).resolve().parents[2]
    base_url = os.getenv("BASE_URL", PUBLIC_BASE_URL).strip() or PUBLIC_BASE_URL
    site_title = os.getenv("SITE_TITLE", DEFAULT_SITE_TITLE).strip() or DEFAULT_SITE_TITLE
    result = generate_pinterest_rss_feeds(
        repo_root=repo_root,
        base_url=base_url,
        site_title=site_title,
        verify_media_exists=True,
    )
    print(
        f"Pinterest RSS generated: rss.xml ({result['global_count']} items), "
        f"{len(result['board_feeds'])} board feeds (min_date={result['min_date']})"
    )


if __name__ == "__main__":
    main()
