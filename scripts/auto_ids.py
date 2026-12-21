"""
auto_ids.py - give channels with a blank tvg-id one, by name.

tvg_ids.json (repo root) maps a country and a channel-name key to a tvg-id:

    {"us": {"TBS": "tbs.us", "TBSWEST": "TBS(Pacific).us"},
     "ca": {"CTVDRAMACHANNEL": "ctvdramachannel.ca"}}

The country comes from the channel's group ("USA ..." -> us, "CANADA ..." -> ca).
The key is the channel name without decorations or a source prefix
("AT&T:", "PRIME:", "TV:", "RK:" ...), upper-case letters and digits only, with a
trailing EAST/HD dropped - see name_key(). So one entry covers the same channel
in every source group, and channels the provider adds later.

Runs after edits.json, so an id set in Channel Studio always wins, and only
fills ids that are blank. PPV, 24/7 and event groups are skipped.

Only uses the Python standard library.
"""
import json
import re
from pathlib import Path

import apply_playlist_config as APC
import Xtream2m3u as X

SKIP_GROUP = re.compile(r"PPV|24/7|VIP|ON AIR|SPORTS PACK|MARCH MADNESS|CINEMANIA|ONEPLAY", re.I)
PREFIX = re.compile(r"^\s*[A-Z0-9&+/]{1,8}\s*:\s*", re.I)
TAILS = ("EAST", "HD", "FHD", "UHD", "4K", "SD", "FEED")


def country_of_group(group):
    g = X.strip_decorations(group or "").upper()
    if g.startswith("USA"):
        return "us"
    if g.startswith("CANADA"):
        return "ca"
    return None


def name_key(title):
    t = PREFIX.sub("", X.strip_decorations(title or "").upper())
    t = t.replace("&", " AND ").replace("+", " PLUS ")
    words = re.sub(r"[^A-Z0-9 ]", " ", t).split()
    while words and words[-1] in TAILS:
        words = words[:-1]
    return "".join(words)


def load(path):
    path = Path(path)
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    return {c: {k.upper(): v for k, v in table.items()} for c, table in data.items()}


def apply(lines, table):
    """Fill blank tvg-ids in place. Returns how many were filled."""
    if not table:
        return 0
    filled = 0
    for i, line in enumerate(lines):
        if not line.startswith("#EXTINF"):
            continue
        meta, title = APC.split_extinf(line)
        attrs = APC.parse_attributes(meta)
        if attrs.get("tvg-id"):
            continue
        group = attrs.get("group-title", "")
        if SKIP_GROUP.search(group):
            continue
        tvg = table.get(country_of_group(group) or "", {}).get(name_key(title))
        if tvg:
            lines[i] = APC.set_attribute(line, "tvg-id", tvg)
            filled += 1
    return filled
