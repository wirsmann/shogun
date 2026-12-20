"""
favorites.py - per-person favourite channels at the top of each playlist.

favorites.json (repo root) lists channel names per person:

    {
      "wes":  ["Adult Swim", "CP24", "TBS West"],
      "mom":  ["CTV Kitchener"],
      "josh": ["FX"],
      "test": "wes"
    }

A person's list applies to their playlist and its VPN twin (wes -> wes.m3u
and wesv.m3u). A name instead of a list ("test": "wes") reuses that
person's list. Each favourite is COPIED into the group "#FAVS" at the top of
the playlist, in the order listed; the channel also stays in its own group.

Names are matched loosely: case, punctuation and source prefixes such as
"AT&T:" or "PRIME:" are ignored, and "East", "TV" and "HD" are optional
("FX East" finds "FX", "Fuse TV" finds "FUSE"). Write "West" when you want
the West feed. To pick one exact entry, write its full playlist name, e.g.
"AT&T: FX". To pick from one group, add "@ GROUP", e.g.
"Game TV @ USA ENTERTAINMENT". When several channels match, the one with a tvg-id (so it has
a guide) and no source prefix wins. Unmatched names are listed in
work/favorites_report.txt with close suggestions.

Only uses the Python standard library.
"""
import difflib
import json
import re
from pathlib import Path

import apply_playlist_config as APC

GROUP = "#FAVS"
PREFIX_RE = re.compile(r"^\s*[A-Z0-9&+/]{1,8}\s*:\s*", re.I)
OPTIONAL_TAILS = ("EAST", "TV", "HD")


def load_favorites(path):
    path = Path(path)
    if not path.exists():
        return {}
    data = {k.casefold(): v for k, v in json.loads(path.read_text(encoding="utf-8-sig")).items()}
    result = {k: [n for n in v if isinstance(n, str) and n.strip()]
              for k, v in data.items() if isinstance(v, list)}
    # "test": "wes" -> test uses wes's list
    for k, v in data.items():
        if isinstance(v, str) and v.casefold() in result:
            result[k] = result[v.casefold()]
    return result


def person_for(playlist_name, favorites):
    stem = Path(playlist_name).stem.casefold()
    if stem in favorites:
        return stem
    if stem.endswith("v") and stem[:-1] in favorites:
        return stem[:-1]
    return None


def _compact(text):
    return re.sub(r"[^A-Z0-9]", "", text.upper())


def _variants(text):
    """Keys a name can match on: with and without optional tails."""
    words = re.sub(r"[^A-Z0-9 ]", " ", text.upper()).split()
    keys = {"".join(words)}
    while words and words[-1] in OPTIONAL_TAILS:
        words = words[:-1]
        keys.add("".join(words))
    return {k for k in keys if k}


def add_favorites(lines, names):
    """Return (new lines, [(name, chosen title, group) or (name, None, suggestions)])."""
    channels = []   # (index of EXTINF line, title, has prefix, tvg-id, group)
    for i in range(0, len(lines) - 1, 2):
        line = lines[i]
        if not line.startswith("#EXTINF"):
            continue
        meta, title = APC.split_extinf(line)
        attrs = APC.parse_attributes(meta)
        if attrs.get("group-title") == GROUP:
            continue
        bare = PREFIX_RE.sub("", title)
        channels.append((i, title, bare != title, attrs.get("tvg-id", ""), attrs.get("group-title", ""),
                         _variants(bare)))

    picked, report, fav_lines = set(), [], []
    for name in names:
        pool_all = channels
        if "@" in name:   # "Game TV @ USA ENTERTAINMENT" -> only look in that group
            name, group = (part.strip() for part in name.rsplit("@", 1))
            channels = [c for c in pool_all if c[4].casefold() == group.casefold()]
        # An exact title (e.g. "AT&T: FX") picks that entry; otherwise match loosely.
        hits = [c for c in channels if _compact(c[1]) == _compact(name)]
        if not hits or not PREFIX_RE.match(name):
            want = _variants(PREFIX_RE.sub("", name))
            hits = [c for c in channels if c[5] & want] or hits
        if not hits:
            pool = {PREFIX_RE.sub("", c[1]): None for c in channels}
            report.append((name, None, difflib.get_close_matches(name.upper(), list(pool), 3, 0.5)))
            channels = pool_all
            continue
        channels = pool_all
        best = min(hits, key=lambda c: (not c[3], c[2], c[0]))
        if best[0] in picked:
            report.append((name, best[1], "already a favourite"))
            continue
        picked.add(best[0])
        extinf = APC.set_attribute(lines[best[0]], "group-title", GROUP)
        extinf = APC.remove_attribute(extinf, "channel-studio-id")
        fav_lines += [extinf, lines[best[0] + 1]]
        report.append((name, best[1], best[4]))
    return fav_lines + lines, report


def format_report(playlist, report):
    out = [f"== {playlist} =="]
    for name, title, extra in report:
        if title is None:
            hint = f" (did you mean: {', '.join(extra)}?)" if extra else ""
            out.append(f"  NOT FOUND  {name}{hint}")
        elif extra == "already a favourite":
            out.append(f"  duplicate  {name} -> {title}")
        else:
            out.append(f"  ok         {name} -> {title}  [{extra}]")
    return "\n".join(out) + "\n"
