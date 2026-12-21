import unittest

import auto_ids as A

TABLE = {"us": {"AMC": "AMC.us", "HGTV": "HGTV.us"}, "ca": {"AMC": "amccanada.ca"}}


def entry(name, group, tvg_id=""):
    return (f'#EXTINF:-1 tvg-id="{tvg_id}" tvg-name="{name}" group-title="{group}",{name}',
            "http://x/1")


class AutoIdsTests(unittest.TestCase):
    def run_apply(self, *entries):
        lines = [l for e in entries for l in e]
        n = A.apply(lines, TABLE)
        return n, lines[0::2]

    def test_fills_blank_ids_by_name_and_country(self):
        n, out = self.run_apply(entry("AT&T: AMC HD", "USA ENTERTAINMENT"),
                                entry("AMC", "CANADA GENERAL"),
                                entry("HGTV East", "USA AT&T"))
        self.assertEqual(n, 3)
        self.assertIn('tvg-id="AMC.us"', out[0])
        self.assertIn('tvg-id="amccanada.ca"', out[1])
        self.assertIn('tvg-id="HGTV.us"', out[2])

    def test_keeps_existing_ids_and_skips_ppv_and_unknown(self):
        n, out = self.run_apply(entry("AMC", "USA ENTERTAINMENT", "Other.us"),
                                entry("AMC", "USA PPV"),
                                entry("Mystery Channel", "USA ENTERTAINMENT"))
        self.assertEqual(n, 0)
        self.assertIn('tvg-id="Other.us"', out[0])
        self.assertIn('tvg-id=""', out[1])


if __name__ == "__main__":
    unittest.main()
