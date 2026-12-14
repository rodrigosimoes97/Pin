from __future__ import annotations

import json
import tempfile
import unittest
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

from src.app.pinterest_rss import (
    ATOM_NS,
    MEDIA_NS,
    generate_pinterest_rss_feeds,
)
from src.app.pinterest_seo import US_PINTEREST_BOARDS


class TestPinterestRSS(unittest.TestCase):
    def _write_pin_file(self, pinterest_dir: Path, date_str: str, items: list[dict]) -> None:
        pinterest_dir.mkdir(parents=True, exist_ok=True)
        (pinterest_dir / f"{date_str}_pins.json").write_text(
            json.dumps(items, indent=2),
            encoding="utf-8",
        )

    def _create_dummy_png(self, docs_dir: Path, rel_path: str, size: int = 128) -> None:
        target = docs_dir / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"PNG" + b"\x00" * max(0, size - 3))

    def test_cutoff_date_excludes_manual_historical_pins_and_keeps_new_pins(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            docs_dir = root / "docs"
            pin_dir = root / "generated" / "pinterest"

            # Historical pins (posted manually before 2026-12-04)
            self._write_pin_file(
                pin_dir,
                "2026-12-03",
                [
                    {
                        "Title": "Old Manual Pin Should Not Appear",
                        "Media URL": "https://health-ptg.pages.dev/assets/pins/2026-12-03_old_educational.png",
                        "Pinterest board": "Better Sleep & Rest",
                        "Description": "Old pin description that must stay excluded.",
                        "Link": "https://health-ptg.pages.dev/old-post?utm_source=pinterest&utm_medium=organic_social&utm_campaign=old-post&utm_content=pin_educational",
                        "Publish date": "2026-12-03T10:00:00",
                    }
                ],
            )
            self._create_dummy_png(docs_dir, "assets/pins/2026-12-03_old_educational.png")

            # New pins on 2026-12-04 (3 strategic pins)
            new_items = [
                {
                    "Title": "Science of Deep Sleep Recovery",
                    "Media URL": "https://health-ptg.pages.dev/assets/pins/2026-12-04_deep-sleep_educational.png",
                    "Pinterest board": "Better Sleep & Rest",
                    "Description": "Learn how deep sleep stages restore brain and metabolic health.",
                    "Link": "https://health-ptg.pages.dev/deep-sleep?utm_source=pinterest&utm_medium=organic_social&utm_campaign=deep-sleep&utm_content=pin_educational",
                    "Publish date": "2026-12-04T10:00:00",
                },
                {
                    "Title": "Common Sleep Mistakes Harming Recovery",
                    "Media URL": "https://health-ptg.pages.dev/assets/pins/2026-12-04_deep-sleep_problem_solution.png",
                    "Pinterest board": "Better Sleep & Rest",
                    "Description": "Avoid late-evening habits that fragment slow-wave sleep.",
                    "Link": "https://health-ptg.pages.dev/deep-sleep?utm_source=pinterest&utm_medium=organic_social&utm_campaign=deep-sleep&utm_content=pin_problem_solution",
                    "Publish date": "2026-12-04T15:30:00",
                },
                {
                    "Title": "Best Bedtime Habits for Deeper Sleep",
                    "Media URL": "https://health-ptg.pages.dev/assets/pins/2026-12-04_deep-sleep_seo_search.png",
                    "Pinterest board": "Better Sleep & Rest",
                    "Description": "Evidence-based nighttime routines to improve sleep quality.",
                    "Link": "https://health-ptg.pages.dev/deep-sleep?utm_source=pinterest&utm_medium=organic_social&utm_campaign=deep-sleep&utm_content=pin_seo_search",
                    "Publish date": "2026-12-04T20:30:00",
                },
            ]
            self._write_pin_file(pin_dir, "2026-12-04", new_items)
            for suffix, sz in [("educational", 200), ("problem_solution", 300), ("seo_search", 400)]:
                self._create_dummy_png(docs_dir, f"assets/pins/2026-12-04_deep-sleep_{suffix}.png", size=sz)

            result = generate_pinterest_rss_feeds(repo_root=root, verify_media_exists=True)
            self.assertEqual(result["global_count"], 3)
            self.assertEqual(result["board_feeds"]["sleep"], 3)
            self.assertEqual(result["board_feeds"]["gut"], 0)

            rss_tree = ET.parse(docs_dir / "rss.xml")
            rss_root = rss_tree.getroot()
            self.assertEqual(rss_root.tag, "rss")
            self.assertEqual(rss_root.attrib.get("version"), "2.0")

            items = rss_root.findall("./channel/item")
            self.assertEqual(len(items), 3)

            titles = [it.findtext("title") for it in items]
            self.assertNotIn("Old Manual Pin Should Not Appear", titles)
            # Sorted newest slot first (20:30 -> 15:30 -> 10:00)
            self.assertEqual(
                titles,
                [
                    "Best Bedtime Habits for Deeper Sleep",
                    "Common Sleep Mistakes Harming Recovery",
                    "Science of Deep Sleep Recovery",
                ],
            )

            guids = [it.findtext("guid") for it in items]
            self.assertEqual(len(guids), len(set(guids)), "GUIDs must be unique per pin")

            for it in items:
                enclosure = it.find("enclosure")
                media_content = it.find(f"{{{MEDIA_NS}}}content")
                self.assertIsNotNone(enclosure)
                self.assertIsNotNone(media_content)
                assert enclosure is not None and media_content is not None
                self.assertEqual(enclosure.attrib["type"], "image/png")
                self.assertGreater(int(enclosure.attrib["length"]), 0)
                self.assertEqual(media_content.attrib["medium"], "image")

                pub_dt = parsedate_to_datetime(it.findtext("pubDate") or "")
                self.assertLessEqual(pub_dt, datetime.now(timezone.utc))

            # Per-board feed for sleep has 3 items; gut has 0 items
            sleep_tree = ET.parse(docs_dir / "rss" / "sleep.xml")
            self.assertEqual(len(sleep_tree.findall("./channel/item")), 3)
            gut_tree = ET.parse(docs_dir / "rss" / "gut.xml")
            self.assertEqual(len(gut_tree.findall("./channel/item")), 0)
            atom_link = gut_tree.find(f"./channel/{{{ATOM_NS}}}link")
            self.assertIsNotNone(atom_link)

    def test_explicit_exclusions_and_missing_media_protection(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            docs_dir = root / "docs"
            pin_dir = root / "generated" / "pinterest"
            pin_dir.mkdir(parents=True, exist_ok=True)

            (pin_dir / "rss_config.json").write_text(
                json.dumps(
                    {
                        "min_date": "2026-12-04",
                        "max_items": 50,
                        "excluded_dates": ["2026-12-05"],
                        "excluded_slugs": ["already-pinned-slug"],
                        "excluded_links": [
                            "https://health-ptg.pages.dev/partial-post?utm_source=pinterest&utm_medium=organic_social&utm_campaign=partial-post&utm_content=pin_educational",
                        ],
                        "excluded_media_urls": [
                            "https://health-ptg.pages.dev/assets/pins/2026-12-04_partial-post_problem_solution.png",
                        ],
                    }
                ),
                encoding="utf-8",
            )

            self._write_pin_file(
                pin_dir,
                "2026-12-04",
                [
                    {
                        "Title": "Excluded By Slug",
                        "Media URL": "https://health-ptg.pages.dev/assets/pins/2026-12-04_already-pinned-slug_educational.png",
                        "Pinterest board": "Gut Health & Digestion",
                        "Description": "Should be excluded by slug.",
                        "Link": "https://health-ptg.pages.dev/already-pinned-slug?utm_source=pinterest&utm_medium=organic_social&utm_campaign=already-pinned-slug&utm_content=pin_educational",
                        "Publish date": "2026-12-04T10:00:00",
                    },
                    {
                        "Title": "Excluded By Exact Link",
                        "Media URL": "https://health-ptg.pages.dev/assets/pins/2026-12-04_partial-post_educational.png",
                        "Pinterest board": "Gut Health & Digestion",
                        "Description": "Should be excluded by exact link.",
                        "Link": "https://health-ptg.pages.dev/partial-post?utm_source=pinterest&utm_medium=organic_social&utm_campaign=partial-post&utm_content=pin_educational",
                        "Publish date": "2026-12-04T10:00:00",
                    },
                    {
                        "Title": "Excluded By Media URL",
                        "Media URL": "https://health-ptg.pages.dev/assets/pins/2026-12-04_partial-post_problem_solution.png",
                        "Pinterest board": "Gut Health & Digestion",
                        "Description": "Should be excluded by media url.",
                        "Link": "https://health-ptg.pages.dev/partial-post?utm_source=pinterest&utm_medium=organic_social&utm_campaign=partial-post&utm_content=pin_problem_solution",
                        "Publish date": "2026-12-04T15:30:00",
                    },
                    {
                        "Title": "Missing Local Image Should Skip",
                        "Media URL": "https://health-ptg.pages.dev/assets/pins/2026-12-04_missing_seo_search.png",
                        "Pinterest board": "Gut Health & Digestion",
                        "Description": "Missing PNG file.",
                        "Link": "https://health-ptg.pages.dev/missing?utm_source=pinterest&utm_medium=organic_social&utm_campaign=missing&utm_content=pin_seo_search",
                        "Publish date": "2026-12-04T18:00:00",
                    },
                    {
                        "Title": "Allowed Remaining Pin",
                        "Media URL": "https://health-ptg.pages.dev/assets/pins/2026-12-04_partial-post_seo_search.png",
                        "Pinterest board": "Gut Health & Digestion",
                        "Description": "This pin should be emitted in RSS.",
                        "Link": "https://health-ptg.pages.dev/partial-post?utm_source=pinterest&utm_medium=organic_social&utm_campaign=partial-post&utm_content=pin_seo_search",
                        "Publish date": "2026-12-04T20:30:00",
                    },
                    {
                        "Title": "Allowed Remaining Pin Duplicate",
                        "Media URL": "https://health-ptg.pages.dev/assets/pins/2026-12-04_partial-post_seo_search.png",
                        "Pinterest board": "Gut Health & Digestion",
                        "Description": "Duplicate media/link entry should not emit twice.",
                        "Link": "https://health-ptg.pages.dev/partial-post?utm_source=pinterest&utm_medium=organic_social&utm_campaign=partial-post&utm_content=pin_seo_search",
                        "Publish date": "2026-12-04T20:30:00",
                    },
                ],
            )
            self._write_pin_file(
                pin_dir,
                "2026-12-05",
                [
                    {
                        "Title": "Excluded By Date",
                        "Media URL": "https://health-ptg.pages.dev/assets/pins/2026-12-05_date_educational.png",
                        "Pinterest board": "Gut Health & Digestion",
                        "Description": "Excluded date.",
                        "Link": "https://health-ptg.pages.dev/date-excluded?utm_source=pinterest&utm_medium=organic_social&utm_campaign=date-excluded&utm_content=pin_educational",
                        "Publish date": "2026-12-05T10:00:00",
                    }
                ],
            )

            for rel in [
                "assets/pins/2026-12-04_already-pinned-slug_educational.png",
                "assets/pins/2026-12-04_partial-post_educational.png",
                "assets/pins/2026-12-04_partial-post_problem_solution.png",
                "assets/pins/2026-12-04_partial-post_seo_search.png",
                "assets/pins/2026-12-05_date_educational.png",
            ]:
                self._create_dummy_png(docs_dir, rel)

            result = generate_pinterest_rss_feeds(repo_root=root, verify_media_exists=True)
            self.assertEqual(result["global_count"], 1)

            rss_tree = ET.parse(docs_dir / "rss.xml")
            items = rss_tree.findall("./channel/item")
            self.assertEqual(len(items), 1)
            self.assertEqual(items[0].findtext("title"), "Allowed Remaining Pin")

    def test_repo_generated_feeds_exist_valid_and_exclude_pre_cutoff_pins(self) -> None:
        repo_root = Path(__file__).resolve().parents[1]
        docs_dir = repo_root / "docs"
        config_path = repo_root / "generated" / "pinterest" / "rss_config.json"

        self.assertTrue(config_path.exists(), "rss_config.json deve existir")
        config_data = json.loads(config_path.read_text(encoding="utf-8"))
        self.assertEqual(config_data.get("min_date"), "2026-12-04")

        global_feed = docs_dir / "rss.xml"
        self.assertTrue(global_feed.exists(), "docs/rss.xml deve existir")
        global_tree = ET.parse(global_feed)
        self.assertEqual(global_tree.getroot().tag, "rss")

        for it in global_tree.findall("./channel/item"):
            pub_dt = parsedate_to_datetime(it.findtext("pubDate") or "")
            self.assertGreaterEqual(pub_dt.date().isoformat(), "2026-12-04")

        for tag in US_PINTEREST_BOARDS:
            board_feed = docs_dir / "rss" / f"{tag}.xml"
            self.assertTrue(board_feed.exists(), f"Feed da pasta ausente: {board_feed}")
            board_tree = ET.parse(board_feed)
            self.assertEqual(board_tree.getroot().tag, "rss")

        headers_text = (docs_dir / "_headers").read_text(encoding="utf-8")
        self.assertIn("/rss.xml", headers_text)
        self.assertIn("application/rss+xml", headers_text)

    def test_empty_site_title_falls_back_to_default_site_title(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            for blank_title in ("", "   "):
                generate_pinterest_rss_feeds(repo_root=root, site_title=blank_title)
                rss_tree = ET.parse(root / "docs" / "rss.xml")
                self.assertEqual(
                    rss_tree.findtext("./channel/title"),
                    "Practical US Health Notes — Pinterest Pins Feed",
                )
                self.assertIn(
                    "Practical US Health Notes",
                    rss_tree.findtext("./channel/description") or "",
                )
                sleep_tree = ET.parse(root / "docs" / "rss" / "sleep.xml")
                self.assertEqual(
                    sleep_tree.findtext("./channel/title"),
                    "Practical US Health Notes — Better Sleep & Rest",
                )


if __name__ == "__main__":
    unittest.main()
