import json
import tempfile
import unittest
from pathlib import Path

import favorites as F

LINES = [
    '#EXTINF:-1 tvg-id="" tvg-name="AT&T: FX" group-title="USA AT&T",AT&T: FX', "http://x/1",
    '#EXTINF:-1 tvg-id="fx.ca" tvg-name="FX" group-title="CANADA ENTERTAINMENT" channel-studio-id="abc",FX', "http://x/2",
    '#EXTINF:-1 tvg-id="FX(Pacific).us" group-title="USA ENTERTAINMENT",FX WEST', "http://x/3",
    '#EXTINF:-1 tvg-id="" group-title="USA MUSIC",FUSE', "http://x/4",
]


class FavoritesTests(unittest.TestCase):
    def test_copies_favourites_to_top_in_order(self):
        new, report = F.add_favorites(list(LINES), ["FX West", "FX East", "Fuse TV", "Laugh TV", "FX"])
        self.assertEqual(new[len(new) - len(LINES):], LINES)          # originals untouched
        favs = new[:len(new) - len(LINES)]
        self.assertEqual(favs[1::2], ["http://x/3", "http://x/2", "http://x/4"])
        self.assertTrue(all('group-title="#FAVS"' in l for l in favs[0::2]))
        self.assertNotIn("channel-studio-id", favs[2])
        self.assertIn('tvg-id="fx.ca"', favs[2])                        # has a guide, so preferred
        self.assertEqual(report[3][1], None)                            # Laugh TV not found
        self.assertEqual(report[4][2], "already a favourite")

    def test_exact_prefixed_name_picks_that_entry(self):
        new, _ = F.add_favorites(list(LINES), ["AT&T: FX"])
        self.assertEqual(new[1], "http://x/1")

    def test_group_filter(self):
        new, report = F.add_favorites(list(LINES), ["FX @ USA AT&T", "FUSE @ CANADA ENTERTAINMENT"])
        self.assertEqual(new[1], "http://x/1")
        self.assertIsNone(report[1][1])

    def test_person_for_vpn_twin(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "f.json"
            p.write_text(json.dumps({"Wes": ["FX"], "mom": [], "test": "wes"}), encoding="utf-8")
            favs = F.load_favorites(p)
        self.assertEqual(F.person_for("wesv.m3u", favs), "wes")
        self.assertEqual(F.person_for("mom.m3u", favs), "mom")
        self.assertIsNone(F.person_for("tom.m3u", favs))
        self.assertEqual(F.person_for("testv.m3u", favs), "test")
        self.assertEqual(favs["test"], ["FX"])


if __name__ == "__main__":
    unittest.main()
