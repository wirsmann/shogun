import unittest

import local_names as N


def entry(title, group="USA LOCALS", tvg_id=""):
    return f'#EXTINF:-1 tvg-id="{tvg_id}" tvg-name="{title}" group-title="{group}",{title}'


class LocalNamesTests(unittest.TestCase):
    def names(self, *entries):
        lines = []
        for e in entries:
            lines += [e, "http://x/1"]
        N.rename(lines)
        return [l.rsplit(",", 1)[1] for l in lines[0::2]]

    def test_formats(self):
        out = self.names(
            entry("CW 21 SHREVEPORT LA (KPXJ)", "USA CW"),
            entry("SEATTLE WA KING NBC 5 (A)", "USA NBC"),
            entry("NBC 3 (KSNV) LAS VEGAS (H)", "USA NBC"),
            entry("CW 54 [BALTIMORE]", "USA CW", "WNUV.us"),
            entry("CW PIX 11"),
        )
        self.assertEqual(out, ["CW 21 Shreveport KPXJ", "NBC 5 Seattle KING",
                               "NBC 3 Las Vegas KSNV", "CW 54 Baltimore WNUV",
                               "CW 11 New York WPIX"])

    def test_city_from_other_entries_and_skips(self):
        out = self.names(
            entry("CBS 2 (WBBM) CHICAGO", "USA CBS"),
            entry("CBS (WBBM)", "USA CBS"),
            entry("NBC 10 (WCAU) PHILADELPHIA (A)", "USA NBC"),
            entry("PHILADELPHIA PA WCAU NBC 10 (A)", "USA NBC"),
            entry("NBC (WCAU) LOS ANGELES CA (D)", "USA NBC"),
            entry("NBC SPORTS BOSTON (A)", "USA NBC"),
            entry("CW 11", "CANADA ENTERTAINMENT"),
        )
        self.assertEqual(out[1], "CBS Chicago WBBM")
        self.assertEqual(out[4], "NBC Philadelphia WCAU")
        self.assertEqual(out[5:], ["NBC SPORTS BOSTON (A)", "CW 11"])

    def test_canada_locals(self):
        lines = []
        for t in ["CITYTV TORONTO", "CTV 2 OTTAWA", "GLLOBL EDMONTON", "CTV ATLANTIC (ATV MONCTON)",
                  "CTV SASKATOON SASKATCHEWAN", "GLOBAL CALAGRY SD", "CTV KITCHENER"]:
            lines += [entry(t, "CANADA LOCALS"), "http://x/1"]
        N.rename_canada(lines)
        self.assertEqual([l.rsplit(",", 1)[1] for l in lines[0::2]],
                         ["CITY TV TORONTO", "CTV2 OTTAWA", "GLOBAL EDMONTON", "CTV MONCTON",
                          "CTV SASKATOON", "GLOBAL CALGARY SD", "CTV KITCHENER"])

    def test_strip_quality_tail(self):
        lines = []
        for t in ["GLOBAL CALGARY SD", "NBA: MIAMI HEAT HD", "NBA: MIAMI HEAT SD", "HDNET", "TV SD"]:
            lines += [entry(t, "ANY"), "http://x/1"]
        N.strip_quality_tail(lines)
        self.assertEqual([l.rsplit(",", 1)[1] for l in lines[0::2]],
                         ["GLOBAL CALGARY", "NBA: MIAMI HEAT", "NBA: MIAMI HEAT", "HDNET", "TV"])


if __name__ == "__main__":
    unittest.main()
