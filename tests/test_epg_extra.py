import gzip
import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

import build
import epg_extra

WEBGRAB = b"""<?xml version="1.0" encoding="UTF-8"?>
<tv>
<channel id="amc.us"><display-name>AMC</display-name></channel>
<channel id="cbccalgary.ca"><display-name>CBC Calgary</display-name></channel>
<channel id="cnn.us"><display-name>CNN</display-name></channel>
<programme start="20261220120000 +0000" stop="20261220130000 +0000" channel="amc.us"><title>WebGrab Movie</title></programme>
<programme start="20261220120000 +0000" stop="20261220130000 +0000" channel="cbccalgary.ca"><title>Calgary News</title></programme>
<programme start="20261220120000 +0000" stop="20261220130000 +0000" channel="cnn.us"><title>CNN News</title></programme>
</tv>
"""

GITHUB = b"""<?xml version="1.0" encoding="UTF-8"?>
<tv>
<channel id="hbo.us2"><display-name>HBO East</display-name></channel>
<programme start="20261220200000 +0000" stop="20261220220000 +0000" channel="hbo.us2"><title>HBO Movie</title></programme>
<programme start="20261220220000 +0000" stop="20261220210000 +0000" channel="hbo.us2"><title>Broken</title></programme>
</tv>
"""

PAGE = """<html><body>
<div class="list-group-item" data-st="2026-12-20 12:00:00" data-duration="120" data-showname="Good Movie" data-description="d"></div>
<div class="list-group-item" data-st="2026-07-01 12:00:00" data-duration="30" data-showname="Summer Show"></div>
<div class="list-group-item" data-duration="30" data-showname="No start"></div>
</body></html>"""

PLAYLIST_IDS = {i.lower(): i for i in ["AMC.us", "CBRT.ca", "HBO.us", "cnn.us", "TMC.us"]}
MAPPINGS = {
    "amc.us": "https://www.tvpassport.com/tv-listings/stations/amc/1",
    "CBRT.ca": "provider:cbccalgary.ca",
    "hbo.us": "externalepg:HBO.us2",
    "TMC.us": "https://www.tvpassport.com/tv-listings/stations/tmc/2",
    "notinplaylist.us": "externalepg",
    "cnn.us": "",
}


class FakeResponse:
    def __init__(self, body):
        self.body = body.encode()

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class FakeOpener:
    def __init__(self, pages):
        self.pages = pages
        self.urls = []

    def open(self, url, timeout=None):
        self.urls.append(url)
        for prefix, body in self.pages.items():
            if url.startswith(prefix):
                if body is None:
                    raise OSError("HTTP Error 403")
                return FakeResponse(body)
        raise AssertionError(url)


class EpgExtraTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        (self.dir / "map.json").write_text(json.dumps(MAPPINGS), encoding="utf-8")
        cache = self.dir / "github"
        cache.mkdir()
        (cache / "epg6.xml.gz").write_bytes(gzip.compress(GITHUB))
        self.cache = cache

    def tearDown(self):
        self.tmp.cleanup()

    def supplement(self, pages):
        opener = FakeOpener(pages)
        with patch.object(epg_extra, "tvpassport_session", return_value=opener), \
             patch.object(epg_extra.urllib.request, "urlopen", side_effect=OSError("offline")):
            data = epg_extra.build_supplement(PLAYLIST_IDS, self.dir / "map.json", [WEBGRAB], self.cache)
        return data, opener

    def test_supplement_replaces_webgrab_for_mapped_channels(self):
        data, opener = self.supplement({
            "https://www.tvpassport.com/tv-listings/stations/amc/1": PAGE,
            "https://www.tvpassport.com/tv-listings/stations/tmc/2": None,   # blocked
        })
        g = build.Guide()
        ids, _, _ = g.add(data, "epg_extra")
        g.add(WEBGRAB, "list1", skip_ids=ids)
        progs = {}
        for low, raw, block in g.programmes:
            progs.setdefault(raw.decode(), []).append(block)

        self.assertEqual(ids, {b"amc.us", b"cbrt.ca", b"hbo.us"})   # TMC failed: not declared
        amc = b"".join(progs["AMC.us"])
        self.assertIn(b"Good Movie", amc)
        self.assertNotIn(b"WebGrab Movie", amc)                       # mapping wins
        self.assertIn(b'start="20261220170000 +0000"', amc)           # EST -> UTC
        self.assertIn(b'start="20260701160000 +0000"', amc)           # EDT -> UTC
        self.assertIn(b"Calgary News", b"".join(progs["CBRT.ca"]))     # provider alias
        self.assertEqual(len(progs["HBO.us"]), 1)                     # broken stop dropped
        self.assertIn(b"CNN News", b"".join(progs["cnn.us"]))          # unmapped: WebGrab
        self.assertEqual(len([u for u in opener.urls if "/amc/" in u]), epg_extra.EPG_DAYS)

    def test_nothing_mapped_returns_none(self):
        (self.dir / "map.json").write_text("{}", encoding="utf-8")
        data, _ = self.supplement({})
        self.assertIsNone(data)

    def test_eastern_to_utc_dst_edges(self):
        f = epg_extra._eastern_to_utc
        self.assertEqual(f(datetime(2026, 3, 8, 1, 59)).hour, 6)
        self.assertEqual(f(datetime(2026, 3, 8, 3, 0)).hour, 7)
        self.assertEqual(f(datetime(2026, 11, 1, 2, 0)).hour, 7)


if __name__ == "__main__":
    unittest.main()
