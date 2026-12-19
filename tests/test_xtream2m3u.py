import csv
import gzip
import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import Xtream2m3u
import build


class TidyGroupTests(unittest.TestCase):
    def test_replaces_country_prefixes_in_group_titles(self):
        examples = {
            "CA| GENERAL EN": "CANADA ENTERTAINMENT",
            "US| SPORTS": "USA SPORTS",
            "UK| NEWS": "UK NEWS",
        }
        for original, expected in examples.items():
            with self.subTest(original=original):
                self.assertEqual(Xtream2m3u.tidy_group(original), expected)

    def test_custom_replacement_can_be_added(self):
        with patch.dict(Xtream2m3u.GROUP_REPLACEMENTS, {"NZ|": "NEW ZEALAND"}):
            self.assertEqual(Xtream2m3u.tidy_group("NZ| SPORTS"), "NEW ZEALAND SPORTS")

    def test_group_alias_is_normalized_before_other_group_rules(self):
        source = "CANADA ᴴᴰ/ᴿᴬᵂ ⁶⁰ᶠᵖˢ"
        self.assertEqual(Xtream2m3u.normalize_group(source), "CANADA ENTERTAINMENT")
        self.assertEqual(Xtream2m3u.tidy_group(source), "CANADA ENTERTAINMENT")
        self.assertIn('group-title="CANADA ENTERTAINMENT"', Xtream2m3u.extinf("Channel", source))
        self.assertIn('group-title="CANADA DOCUMENTARY"',
                      Xtream2m3u.extinf("Channel", "CANADA Documentary"))

    def test_category_map_normalizes_group_aliases_when_loaded(self):
        category = {"category_id": "1", "category_name": "CANADA ᴴᴰ/ᴿᴬᵂ ⁶⁰ᶠᵖˢ"}
        with patch.object(Xtream2m3u, "api", return_value=[category]):
            self.assertEqual(
                Xtream2m3u.cat_map("server", "user", "password", "categories"),
                {"1": "CANADA ENTERTAINMENT"},
            )

    def test_channel_group_moves_keep_the_source_country(self):
        examples = (
            ("A&E", "USA ENTERTAINMENT", "USA Documentary"),
            ("ABC Spark", "CA| CANADA GENERAL", "CANADA ENTERTAINMENT"),
            ("LifeTime", "CANADA GENERAL 2", "CANADA ENTERTAINMENT"),
            ("AMC", "USA ENTERTAINMENT", "USA MOVIES ᴴᴰ/ᴿᴬᵂ ⁶⁰ᶠᵖˢ"),
            ("crave3", "CANADA GENERAL", "CANADA Movies"),
            ("CNN", "USA GENERAL", "USA NEWS ᴴᴰ/ᴿᴬᵂ ⁶⁰ᶠᵖˢ"),
            ("CP24 BACKUP", "CANADA GENERAL", "CANADA News"),
            ("HGTV", "CA| GENERAL EN", "CANADA DOCUMENTARY"),
            ("BBC WORLD NEWS", "CA| DOCUMENTARY EN", "CANADA News"),
            ("LIFETIME", "CA| DOCUMENTARY EN", "CANADA ENTERTAINMENT"),
            ("LIFETIME", "USA DOCUMENTARY", "USA ENTERTAINMENT ᴴᴰ/ᴿᴬᵂ ⁶⁰ᶠᵖˢ"),
            ("ANIMAL PLANET", "CA| DOCUMENTARY EN", "CANADA Documentary"),
            ("TMN 1", "CA| GENERAL EN", "CANADA Movies"),
            ("HISTORIA", "CA| GENERAL EN", "CANADA Documentary"),
            ("INVESTIGATION DISCOVERY", "CA| GENERAL EN", "CANADA DOCUMENTARY"),
            ("HBO", "US| MOVIES ᴴᴰ/ᴿᴬᵂ ⁶⁰ᶠᵖˢ", "USA MOVIES ᴴᴰ/ᴿᴬᵂ ⁶⁰ᶠᵖˢ"),
            ("HBO MAX ORIGINAL 1", "US| HBO MAX NETWORK", "USA HBO MAX NETWORK"),
            ("CPAC", "CANADA GENERAL 2", "CANADA News"),
        )
        for name, group, expected in examples:
            with self.subTest(name=name, group=group):
                self.assertEqual(Xtream2m3u.move_channel_group(name, group), expected)

    def test_channel_group_moves_ignore_unlisted_channels_and_countries(self):
        self.assertEqual(
            Xtream2m3u.move_channel_group("PRIME: CHAOS ON CAM BY A&E", "USA PRIME"),
            "USA PRIME",
        )
        self.assertEqual(
            Xtream2m3u.move_channel_group("WILD TV", "CANADA GENERAL"),
            "CANADA Documentary",
        )
        self.assertEqual(
            Xtream2m3u.move_channel_group("MINNESOTA WILD", "USA NHL TEAM PPV"),
            "USA NHL TEAM PPV",
        )
        self.assertEqual(
            Xtream2m3u.move_channel_group("CNN", "UK NEWS"),
            "UK NEWS",
        )


class HiddenGroupTests(unittest.TestCase):
    def test_vpn_playlists_use_v_accounts_and_keep_aggressive_filters(self):
        self.assertEqual(build.VPN_PLAYLISTS, {
            "wesv.m3u": "Mainv",
            "testv.m3u": "Mainv",
            "joshv.m3u": "Joshv",
            "momv.m3u": "Momv",
            "tomv.m3u": "Tomv",
        })
        for playlist in build.VPN_PLAYLISTS:
            if playlist in ("joshv.m3u", "momv.m3u", "testv.m3u", "tomv.m3u"):
                self.assertIn(playlist, Xtream2m3u.AGGRESSIVE_FILTER_PLAYLISTS)
    def test_hides_matching_group_substrings_case_insensitively(self):
        group = "USA TELEMUNDO NETWORK ᴴᴰ/ᴿᴬᵂ ⁶⁰ᶠᵖˢ"
        self.assertTrue(Xtream2m3u.hidden_group(group))
        self.assertTrue(Xtream2m3u.hidden_group("usa telemundo network"))
        self.assertFalse(Xtream2m3u.hidden_group("USA NEWS"))

    def test_additional_substrings_can_be_configured(self):
        with patch.object(Xtream2m3u, "HIDDEN_GROUP_SUBSTRINGS",
                          ("TELEMUNDO NETWORK", "LOCAL SPORTS")):
            self.assertTrue(Xtream2m3u.hidden_group("US LOCAL SPORTS HD"))

    def test_group_filter_ignores_invisible_unicode_markers(self):
        group = "USA \ufe0fHULU NETWORK ᴿᴬᵂ ⁶⁰ᶠᵖˢ"
        self.assertTrue(Xtream2m3u.hidden_group(group, "mom.m3u"))
        self.assertFalse(Xtream2m3u.hidden_group(group, "wes.m3u"))

    def test_josh_and_mom_filters_apply_only_to_their_playlists(self):
        groups = (
            "USA 24/7 ACTION",
            "USA B/R MAX SPORTS PPV",
            "USA BTN+ PPV",
            "USA GOLF PPV",
            "USA MATCHROOM PPV",
            "USA MLB TEAM PPV",
            "USA MLS PPV",
            "USA NCAAF PPV",
        )
        for group in groups:
            with self.subTest(group=group):
                self.assertTrue(Xtream2m3u.hidden_group(group, "josh.m3u"))
                self.assertTrue(Xtream2m3u.hidden_group(group, "mom.m3u"))
                self.assertFalse(Xtream2m3u.hidden_group(group, "wes.m3u"))
        self.assertTrue(Xtream2m3u.hidden_group("US| MLS PPV ⁽ᴮᴷ⁾", "josh.m3u"))
        self.assertFalse(Xtream2m3u.hidden_group("US| MLS PPV ⁽ᴮᴷ⁾", "wes.m3u"))

    def test_flo_filter_matches_anywhere_in_the_group_title(self):
        self.assertTrue(Xtream2m3u.hidden_group("USA FLO COLLEGE PPV", "josh.m3u"))
        self.assertTrue(Xtream2m3u.hidden_group("SPECIAL USA FLO RACING PPV", "mom.m3u"))


class EpgDownloadTests(unittest.TestCase):
    def test_saves_unfiltered_vendor_xmltv_before_filtering_the_regular_guide(self):
        source = (
            b'<?xml version="1.0" encoding="UTF-8"?>'
            b'<tv generator-info-name="Vendor">'
            b'<channel id="keep"><display-name>Keep</display-name></channel>'
            b'<channel id="other"><display-name>Other</display-name></channel>'
            b'<programme start="20261208200000 +0000" stop="20261208210000 +0000" '
            b'channel="keep"><title>Keep listing</title></programme>'
            b'<programme start="20261208200000 +0000" stop="20261208210000 +0000" '
            b'channel="other"><title>Other listing</title></programme>'
            b'</tv>'
        )

        class GzipResponse(io.BytesIO):
            headers = {"Content-Encoding": "gzip"}

        with tempfile.TemporaryDirectory() as directory:
            raw_path = Path(directory) / "EPGStrong.xml"
            filtered_path = Path(directory) / "EPG.xml"
            response = GzipResponse(gzip.compress(source))
            with patch.object(Xtream2m3u.urllib.request, "urlopen", return_value=response):
                counts = Xtream2m3u.save_epg(
                    "https://provider", "user", "password", {"keep"},
                    str(filtered_path), raw_path=str(raw_path),
                )

            self.assertEqual(raw_path.read_bytes(), source)
            self.assertEqual(counts, (1, 1))
            self.assertIn(b'<channel id="keep">', filtered_path.read_bytes())
            self.assertNotIn(b'<channel id="other">', filtered_path.read_bytes())


class ChannelNameRemovalTests(unittest.TestCase):
    def test_removal_terms_require_complete_space_delimited_words(self):
        examples = (
            ("ADDIK TV", "ADDIK TV"),
            ("PRIME: ADDIK TV HD", "ADDIK TV"),
            ("ZEE TV CANADA", "ZEE TV CANADA"),
            ("CHANNEL TVA HD", "TVA"),
            ("AWARDS", None),
            ("CTV", None),
            ("VTMER", None),
        )
        for name, expected in examples:
            with self.subTest(name=name):
                self.assertEqual(Xtream2m3u.channel_name_removal_rule(name), expected)

    def test_exact_channel_exception_overrides_a_removal_term(self):
        with patch.object(Xtream2m3u, "CHANNEL_NAME_REMOVAL_EXCEPTIONS",
                          frozenset(("RDS HD",))):
            self.assertIsNone(Xtream2m3u.channel_name_removal_rule("RDS HD"))
            self.assertEqual(Xtream2m3u.channel_name_removal_rule("RDS"), "RDS")

    def test_removed_channel_report_appends_playlist_rows(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            report = Path(temp_dir) / "removed_channels.csv"
            Xtream2m3u.write_removed_channels_report(
                str(report), "mom.m3u", [("ADDIK TV", "CANADA GENERAL", "ADDIK TV")],
                reset=True,
            )
            Xtream2m3u.write_removed_channels_report(
                str(report), "josh.m3u", [("RDS", "CANADA NEWS", "RDS")],
            )
            with report.open(encoding="utf-8", newline="") as stream:
                rows = list(csv.DictReader(stream))
            self.assertEqual([row["playlist"] for row in rows], ["mom.m3u", "josh.m3u"])
            self.assertEqual([row["matched_rule"] for row in rows], ["ADDIK TV", "RDS"])


class TidyNameTests(unittest.TestCase):
    def test_removes_quality_and_region_markers(self):
        examples = {
            "CBC HD": "CBC",
            "TSN 4K": "TSN",
            "CTV (CA)": "CTV",
            "Sportsnet (HD)": "Sportsnet",
            "Global (R)": "Global",
            "News-HD": "News",
            "HD": "",
        }
        for original, expected in examples.items():
            with self.subTest(original=original):
                self.assertEqual(Xtream2m3u.tidy_name(original), expected)

    def test_applies_spelling_and_name_replacements(self):
        examples = {
            "ATLENTIC NEWS": "ATLANTIC NEWS",
            "CITY CALGARY": "CITYTV CALGARY",
            "CITY CALGARY HD": "CITYTV CALGARY",
        }
        for original, expected in examples.items():
            with self.subTest(original=original):
                self.assertEqual(Xtream2m3u.tidy_name(original), expected)

    def test_name_cleanup_can_be_extended(self):
        with patch.dict(Xtream2m3u.CHANNEL_NAME_REPLACEMENTS,
                        {"OLD NAME": "NEW NAME"}):
            self.assertEqual(Xtream2m3u.tidy_name("OLD NAME HD"), "NEW NAME")


if __name__ == "__main__":
    unittest.main()
