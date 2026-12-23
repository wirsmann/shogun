#!/usr/bin/env python3
"""
xtream2m3u.py - Turn an Xtream Codes login into an M3U playlist.

Usage:
    python xtream2m3u.py http://provider.com:8080 USERNAME PASSWORD
    python xtream2m3u.py http://provider.com USER PASS --movies --series -o my.m3u
    python xtream2m3u.py http://provider.com USER PASS --no-uk   (drop all UK groups)

Live TV goes to playlist.m3u (-o to rename). Movies, series and adult content
(--movies, --series, --keep-adult) go to separate files next to it:
playlist_movies.m3u, playlist_series.m3u, playlist_adult.m3u (--single puts
everything in one file). Any file over --max-mb (default 95, under GitHub's
100 MB limit) is split into _part2, _part3...

By default live TV is filtered to US, Canada, UK and sports groups, and
adult categories are removed everywhere (--keep-adult keeps them). Only
category names are checked, not channel or title names. Groups starting with a code in
DEFAULT_EXCLUDE (AR, FR, DE, AU, ...) are always dropped, even sports, and so
are Canadian French groups ("CA| ... FR"), and so are channels whose name
starts with a foreign code ("FR: ...", "IT| ...", see NAME_CODES_KEEP). Names are tidied: "EN" is dropped
from the end of group names and NAME_PREFIXES ("US:", "CA EN:", ...) from
the start of channel names. Use --countries, --no-sports, --exclude or --all to change the
live TV filter. Movie and series categories are kept only if their name
starts with a word in VOD_ALLOW (ENGLISH, EN, NETFLIX, DISNEY+, ...)
(--vod-all keeps them all), and series episodes are fetched --workers at a
time (default 10). --list-categories saves every category name, marked
KEEP or DROP, to categories.txt.
Edit GROUP_REPLACEMENTS below to rename text in emitted group titles.
Edit HIDDEN_GROUP_SUBSTRINGS below to hide groups by matching part of their name.
Edit CHANNEL_NAME_REMOVAL_TERMS to remove live channels by complete words/phrases;
gitScript.ps1 records matching removals in removed_channels.csv.

The TV guide is saved to EPG.xml (--epg-file to rename, --no-epg to skip),
trimmed to just the live channels kept in the playlist. Use --raw-epg-file to
also save the provider's unfiltered XMLTV feed. Channels in the
groups listed in GAME_EPG_GROUPS (NHL, TSN+, Sportsnet, Sportsnet+,
Paramount+, FIFA+, UFC, PPV EVENT, CBC and ESPN+ PPV) get guide entries made from
their names, e.g. "NHL 01: 7pm Mammoth @ Canadiens".

Only uses the Python standard library - nothing to install.
"""
import argparse
import concurrent.futures
import csv
import datetime
import functools
import gzip
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
import unicodedata

UA = "Mozilla/5.0 (xtream2m3u)"


def api(base, user, pw, action=None, **extra):
    params = {"username": user, "password": pw}
    if action:
        params["action"] = action
    params.update(extra)
    url = f"{base}/player_api.php?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode("utf-8", errors="replace"))


def clean(s):
    return str(s or "").replace('"', "'").replace("\n", " ").strip()


def extinf(name, group, logo="", tvg_id=""):
    group = clean(normalize_group(group)).upper()
    return (f'#EXTINF:-1 tvg-id="{clean(tvg_id)}" tvg-name="{clean(name)}" '
            f'tvg-logo="{clean(logo)}" group-title="{group}",{clean(name)}')


def format_expiry(exp):
    """Turn the panel's Unix timestamp into a readable date plus days left."""
    if exp in (None, "", "0", 0, "null"):
        return "Never (unlimited)"
    try:
        ts = int(float(exp))
    except (TypeError, ValueError):
        return str(exp)
    when = datetime.datetime.fromtimestamp(ts)
    days = (when.date() - datetime.date.today()).days
    if days > 0:
        left = f"{days} day{'s' if days != 1 else ''} left"
    elif days == 0:
        left = "expires today"
    else:
        left = f"EXPIRED {-days} day{'s' if days != -1 else ''} ago"
    return f"{when:%a %b %d, %Y %I:%M %p} ({left})"


def xmltv_time(t):
    """Parse an XMLTV time like '20261107220000 +0100'. Returns None if invalid."""
    t = str(t or "").strip()
    try:
        when = datetime.datetime.strptime(t[:14], "%Y%m%d%H%M%S")
    except ValueError:
        return None
    m = re.search(r"([+-])(\d\d):?(\d\d)$", t[14:].strip())
    if m:
        off = datetime.timedelta(hours=int(m.group(2)), minutes=int(m.group(3)))
        when -= off if m.group(1) == "+" else -off
    return when


# Groups whose channel names carry the event, and the label shown in the guide.
# Name styles understood (times are Eastern unless the name says otherwise):
#   "NHL 01: 7pm Mammoth @ Canadiens"                          12-hour, today
#   "LIVE EVENT 06 - 11am/2pm Buatsi v Hutchinson 2"           first time of a range
#   "Boxing 6: Canelo vs Mbilli UK 2:00pm"                     UK time
#   "LaLiga: Valencia vs. Real Madrid @ Nov 7 14:30 :TSN+ 57"  date + 24-hour
#   "NHL: Montreal vs Toronto @ Nov 7 7:00 PM :Sportsnet+ 18"  date + 12-hour
#   "LIVE | ESPOIR FC VS. AS FAN | Sat 07 Nov 10:15 EST (US)"  FIFA+
#   "PPV EVENT 10: UFC FN Acosta vs. Walker (11.7 8:00 PM ET)" month.day
#   "CBC 8: sports|USPORTS Mens Rugby - 19/10 14:00"           day/month
#   "UFC 01 : ... start:2026-11-08 01:55:00 stop:2026-11-08 06:00:00"  CET
#   "US (ESPN+ 040) | North Dakota vs. Winthrop Nov 07 12:00PM ET (2026-11-07 12:00:05)"
GAME_EPG_GROUPS = {
    "US| NHL PPV": "NHL",
    "CA| TSN+ PPV": "TSN+",
    "CA| SPORTSNET PPV": "Sportsnet",
    "CA| SPORTSNET+ PPV": "Sportsnet+",
    "US| PARAMOUNT+ PPV": "Paramount+",
    "US| FIFA+ PPV": "FIFA+",
    "US| UFC PPV": "UFC",
    "US| PPV EVENT": "PPV",
    "US| PPV EVENT ⁽ᴮᴷ⁾": "PPV",
    "CA| CBC PPV": "CBC",
    "US| ESPN+ PPV": "ESPN+",
    "US| ESPN+ PPV ⱽᴵᴾ": "ESPN+",
}
GAME_HOURS = 3  # default length of an event in the guide
LABEL_HOURS = {"FIFA+": 2}  # default length per group label
# Shorter shows, matched against the start of the event title (upper case)
SHORT_SHOWS = {"SPORTSCENTRE": 1, "SC:": 1, "SPORTSNET CENTRAL": 1, "ESPN COLLEGE GAMEDAY": 3}
UFC_TZ = "CET"  # the UFC PPV start:/stop: times are Central European time

MONTHS = {m: i for i, m in enumerate(
    ["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"], 1)}
MON = r"(JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)[A-Z]*\.?"
STARTSTOP_RE = re.compile(r"^(.*?)\s*start:\s*(\d{4})-(\d\d)-(\d\d)[ T](\d\d):(\d\d)(?::\d\d)?"
                          r"(?:\s*stop:\s*(\d{4})-(\d\d)-(\d\d)[ T](\d\d):(\d\d))?", re.I)
FIFA_RE = re.compile(r"\|\s*([^|]+?)\s*\|\s*(?:[A-Z]{3}\s+)?(\d{1,2})\s+" + MON +
                     r"\s+(\d{1,2}):(\d\d)\s*(EST|EDT|ET|GMT|UTC|BST|UK)?", re.I)
PAREN_RE = re.compile(r"^(.*?)\s*\(\s*(\d{1,2})\.(\d{1,2})\s+(\d{1,2}):(\d\d)\s*([ap])\.?m\.?"
                      r"\s*(ET|EST|EDT|GMT|UTC|UK)?\s*\)", re.I)
ISO_RE = re.compile(r"^(.*?)\s*\((\d{4})-(\d\d)-(\d\d)[ T](\d\d):(\d\d)(?::\d\d)?\)\s*$")
DMY_RE = re.compile(r"^(.*?)\s*-\s*(\d{1,2})/(\d{1,2})\s+(\d{1,2}):(\d\d)\s*$")
DATED_RE = re.compile(r"^(.*?)\s*@\s*" + MON + r"\s+(\d{1,2})\s+(\d{1,2}):(\d\d)(?:\s*([ap])\.?m\b)?", re.I)
ZONED12_RE = re.compile(r"^(.*?)\s+(UK|GMT|BST|ET|EST|EDT|PT|PST|PDT)\s+(\d{1,2})(?::(\d\d))?\s*([ap])m\s*$", re.I)
TIME12_RE = re.compile(r"(?<![\d.:/])(\d{1,2})(?::(\d\d))?\s*(am|pm)?"
                       r"(?:\s*/\s*\d{1,2}(?::\d\d)?\s*(am|pm))?\s+(\S.*)$", re.I)
# "Boxing 1 |", "LIVE EVENT 20 -", "PPV EVENT 01:", "UFC 00 :", "CBC 1: sports|"
SLOT_RE = re.compile(r"^\s*[A-Za-z+ ]*?\d{1,3}\s*[:|\-]\s*(?:sports\s*\|\s*)?", re.I)


def xmltv_fmt(dt):
    return dt.strftime("%Y%m%d%H%M%S %z")


def local_time(y, mo, d, h=0, mi=0):
    # Naive local time -> aware, with the right daylight-saving offset for that date
    return datetime.datetime(y, mo, d, h, mi).astimezone()


def eu_summer(y, mo, d):
    # EU/UK summer time: last Sunday of March to last Sunday of October
    def last_sunday(month):
        dt = datetime.date(y, month, 31)
        return dt - datetime.timedelta(days=(dt.weekday() + 1) % 7)
    return last_sunday(3) <= datetime.date(y, mo, d) < last_sunday(10)


def zoned_time(y, mo, d, h, mi, tz=None):
    """Time in a named zone -> your local time. No zone / ET means local."""
    tz = (tz or "").upper()
    offsets = {"UTC": 0, "GMT": 0, "BST": 1, "PST": -8, "PDT": -7}
    if tz in ("UK", "CET"):
        off = (1 if tz == "UK" else 2) if eu_summer(y, mo, d) else (0 if tz == "UK" else 1)
    elif tz == "PT":
        off = -7 if local_time(y, mo, d).utcoffset() == datetime.timedelta(hours=-4) else -8
    elif tz in offsets:
        off = offsets[tz]
    else:
        return local_time(y, mo, d, h, mi)
    zone = datetime.timezone(datetime.timedelta(hours=off))
    return datetime.datetime(y, mo, d, h, mi, tzinfo=zone).astimezone()


def guess_year(mo):
    now = datetime.date.today()
    return now.year + (1 if mo - now.month < -6 else -1 if mo - now.month > 6 else 0)


def hour24(h, ampm):
    h = int(h)
    return h % 12 + (12 if ampm.lower().startswith("p") else 0) if ampm else h


def tidy_title(t):
    t = re.sub(r"^\s*[A-Z]{2}\s*\([^)]*\)\s*\|\s*", "", str(t or ""))  # "US (ESPN+ 001) |"
    t = SLOT_RE.sub("", t)
    # trailing "Nov 07 2:55AM ET" (the time is read from elsewhere in the name)
    t = re.sub(r"\s+" + MON + r"\s+\d{1,2}\s+\d{1,2}:\d\d\s*[AP]M\s*(?:ET|EST|EDT)?\s*$", "", t, flags=re.I)
    m = re.search(r"\s*\(([^()]*)\)\s*$", t)  # "Jaguars vs. Ravens (Jaguars vs. Ravens)"
    if m and m.group(1).strip() and m.group(1).strip() in t[:m.start()]:
        t = t[:m.start()]
    t = re.sub(r"^\s*(?:LIVE|NEXT|ENDED|END)\s*\|\s*", "", t, flags=re.I)
    return re.sub(r"\s{2,}", " ", t).strip(" -|:")


def parse_event(name):
    """Find (start, end_or_None, title) in a channel name, or None."""
    today = datetime.date.today()
    m = STARTSTOP_RE.search(name)
    if m:
        start = zoned_time(*map(int, m.group(2, 3, 4, 5, 6)), UFC_TZ)
        end = zoned_time(*map(int, m.group(7, 8, 9, 10, 11)), UFC_TZ) if m.group(7) else None
        return start, end, m.group(1)
    m = ISO_RE.search(name)
    if m:
        y = int(m.group(2))
        if y > today.year + 1:  # placeholder date on an empty slot, e.g. 2098-12-31
            return None, None, ""
        return local_time(y, *map(int, m.group(3, 4, 5, 6))), None, m.group(1)
    m = FIFA_RE.search(name)
    if m:
        mo = MONTHS[m.group(3).upper()[:3]]
        return zoned_time(guess_year(mo), mo, int(m.group(2)), int(m.group(4)),
                          int(m.group(5)), m.group(6)), None, m.group(1)
    m = PAREN_RE.search(name)
    if m:
        mo = int(m.group(2))
        return zoned_time(guess_year(mo), mo, int(m.group(3)), hour24(m.group(4), m.group(6)),
                          int(m.group(5)), m.group(7)), None, m.group(1)
    m = DMY_RE.search(name)
    if m:
        mo = int(m.group(3))
        return local_time(guess_year(mo), mo, int(m.group(2)), int(m.group(4)),
                          int(m.group(5))), None, m.group(1)
    m = DATED_RE.search(name)
    if m:
        mo = MONTHS[m.group(2).upper()[:3]]
        return local_time(guess_year(mo), mo, int(m.group(3)), hour24(m.group(4), m.group(6)),
                          int(m.group(5))), None, m.group(1)
    m = ZONED12_RE.search(name)
    if m:
        return zoned_time(today.year, today.month, today.day, hour24(m.group(3), m.group(5)),
                          int(m.group(4) or 0), m.group(2)), None, m.group(1)
    pos = 0
    while True:  # first "7pm" / "9:25am" / "11am/2pm" style time in the name
        m = TIME12_RE.search(name, pos)
        if not m:
            return None
        ampm = m.group(3) or m.group(4)
        if ampm:
            return local_time(today.year, today.month, today.day, hour24(m.group(1), ampm),
                              int(m.group(2) or 0)), None, m.group(5)
        pos = m.start() + 1


def event_length(title, label=""):
    up = title.upper()
    if " IN 30" in up:
        return datetime.timedelta(minutes=30)
    for prefix, hours in SHORT_SHOWS.items():
        if up.startswith(prefix):
            return datetime.timedelta(hours=hours)
    return datetime.timedelta(hours=LABEL_HOURS.get(label, GAME_HOURS))


def game_programmes(name, label="NHL"):
    """Guide entries for one event channel, built from its name."""
    now = datetime.datetime.now()
    day = local_time(now.year, now.month, now.day)
    day_end = day + datetime.timedelta(days=1, hours=6)
    name = name.strip()

    try:
        found = parse_event(name)
    except ValueError:  # impossible date such as 31/02
        found = None
    title = tidy_title(found[2]) if found else ""
    if not found or not title:
        rest = tidy_title(name)
        if (not rest or found or name.endswith(("-", ":")) or name.startswith(":")
                or "NO EVENT" in name.upper() or re.fullmatch(r"[A-Za-z+ ]*\d{1,3}", name)):
            return [(day, day_end, "No event scheduled", f"Nothing on this {label} channel right now.")]
        return [(day, day_end, rest, name)]  # a normal channel, e.g. "BOX OFFICE HD"

    start, end, _ = found
    if not end or end <= start:
        end = start + event_length(title, label)
    nice = title.replace(" @ ", " at ")
    when = start.strftime("%a %b %d, %I:%M %p").replace(" 0", " ")
    out = []
    if start > day:
        out.append((day, start, f"Up next: {title}", f"{label}: {nice} starts {when}."))
    out.append((start, end, title, f"{label}: {nice}"))
    out.append((end, max(day_end, end + datetime.timedelta(hours=1)), f"Ended: {title}",
                f"{label}: {nice} has ended."))
    return out


def game_epg_xml(extra):
    """XML for generated channels: extra is a list of (tvg_id, name, logo, label)."""
    chans, progs = [], []
    for cid, name, logo, label in extra:
        ch = ET.Element("channel", id=cid)
        ET.SubElement(ch, "display-name").text = name
        if logo:
            ET.SubElement(ch, "icon", src=logo)
        ch.tail = "\n"
        chans.append(ET.tostring(ch, encoding="utf-8"))
        for start, stop, title, desc in game_programmes(name, label):
            pr = ET.Element("programme", start=xmltv_fmt(start), stop=xmltv_fmt(stop), channel=cid)
            ET.SubElement(pr, "title").text = title
            ET.SubElement(pr, "desc").text = desc
            ET.SubElement(pr, "category").text = "Sports"
            pr.tail = "\n"
            progs.append(ET.tostring(pr, encoding="utf-8"))
    return chans, progs


def parse_xmltv(src, keep_ids):
    channels = {}
    programmes = []
    seen = set()
    ctx = ET.iterparse(src, events=("start", "end"))
    _, root = next(ctx)
    attrs = "".join(f' {k}="{clean(v)}"' for k, v in root.attrib.items())
    for ev, el in ctx:
        if ev != "end" or el.tag not in ("channel", "programme"):
            continue
        if el.tag == "channel":
            cid = str(el.get("id") or "").strip()
            low = cid.lower()
            if cid and (not keep_ids or low in keep_ids) and low not in channels:
                el.tail = "\n"
                channels[low] = (cid, ET.tostring(el, encoding="utf-8"))
        else:
            low = str(el.get("channel") or "").strip().lower()
            start, stop = xmltv_time(el.get("start")), el.get("stop")
            ok_time = start and (stop is None or ((xmltv_time(stop) or start) > start))
            key = (low, el.get("start"))
            if low and ok_time and (not keep_ids or low in keep_ids) and key not in seen:
                seen.add(key)
                el.tail = "\n"
                programmes.append((low, el))
        root.clear()
    return attrs, channels, programmes


def save_epg(base, user, pw, keep_ids, path, extra=(), raw_path=None):
    """Download xmltv.php and save a clean copy, keeping only channels in keep_ids.

    Cleans up common provider problems so strict players (e.g. TiviMate)
    accept it: duplicate channels and programmes, programmes for channels
    that were never declared, bad or backwards start/stop times, and
    channels with no programmes at all. If keep_ids is empty the full
    guide is kept. extra adds generated game channels (see game_epg_xml).
    Returns (channels, programmes) written.
    """
    if raw_path and os.path.abspath(raw_path) == os.path.abspath(path):
        raise ValueError("The raw EPG path must differ from the filtered EPG path.")
    params = urllib.parse.urlencode({"username": user, "password": pw})
    req = urllib.request.Request(f"{base}/xmltv.php?{params}", headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=300) as r:
        src = r
        if (r.headers.get("Content-Encoding") or "").lower() == "gzip" or \
                r.headers.get("Content-Type", "").endswith("gzip"):
            src = gzip.GzipFile(fileobj=r)
        if raw_path:
            raw_tmp = raw_path + ".tmp"
            try:
                with open(raw_tmp, "wb") as raw_file:
                    while True:
                        chunk = src.read(1024 * 1024)
                        if not chunk:
                            break
                        raw_file.write(chunk)
                os.replace(raw_tmp, raw_path)
                with open(raw_path, "rb") as raw_file:
                    attrs, channels, programmes = parse_xmltv(raw_file, keep_ids)
            finally:
                if os.path.exists(raw_tmp):
                    os.remove(raw_tmp)
        else:
            attrs, channels, programmes = parse_xmltv(src, keep_ids)

    # Only keep channels that have programmes, and programmes whose channel is declared
    used = {low for low, _ in programmes if low in channels}
    if keep_ids:  # report what the provider's guide is missing for our channels
        not_listed = sorted(keep_ids - set(channels))
        no_progs = sorted(set(channels) - used)
        print(f"Guide IDs in playlist: {len(keep_ids)} | with listings: {len(used)} | "
              f"not in provider guide: {len(not_listed)} | listed but no programmes: {len(no_progs)}")
        if not_listed:
            print("  e.g. not in provider guide: " + ", ".join(not_listed[:10]))
    extra_chans, extra_progs = game_epg_xml(extra)
    tmp = path + ".tmp"
    with open(tmp, "wb") as out:
        out.write(f'<?xml version="1.0" encoding="UTF-8"?>\n<tv{attrs}>\n'.encode("utf-8"))
        for low, (cid, data) in channels.items():
            if low in used:
                out.write(data)
        for data in extra_chans:
            out.write(data)
        progs = len(extra_progs)
        for low, el in programmes:
            if low in used:
                el.set("channel", channels[low][0])  # match the declared id exactly
                out.write(ET.tostring(el, encoding="utf-8"))
                progs += 1
        for data in extra_progs:
            out.write(data)
        out.write(b"</tv>\n")
    os.replace(tmp, path)
    return len(used) + len(extra_chans), progs


# ---------------------------------------------------------------- name cleanup
# Prefixes removed from the start of live channel names, e.g. "CA EN: CTV" -> "CTV".
# Longer ones first so "CA EN:" wins over "CA:". Add more here (e.g. "TV", "RK").
NAME_PREFIXES = ["CA EN", "US", "CA", "UK"]
NAME_PREFIX_RE = re.compile(r"^\s*(?:%s)\s*:\s*" % "|".join(map(re.escape, NAME_PREFIXES)), re.I)


# Text removed from live channel names. Add entries here to customize cleanup.
CHANNEL_NAME_REMOVALS = ("(CA)", "(HD)", "(R)")
CHANNEL_NAME_REMOVE_RE = re.compile(r"\b(?:HD|4K)\b", re.I)

# Channel logos the provider got wrong; channels using them get no logo, so the
# player falls back to the guide's logo or the channel name. Matched on part
# of the logo URL.
BAD_LOGOS = (
    "/logos/320/13623.png",   # Canal D (French) logo on the NBC "(D)" feeds
)


def channel_logo(url):
    url = str(url or "")
    return "" if any(bad.lower() in url.lower() for bad in BAD_LOGOS) else url


# Whole-name renames for live channels: the channel's full (tidied) name must
# match exactly, case-insensitive. Renamed channels are then sorted into groups
# by their NEW name. Use this for mislabelled channels.
CHANNEL_RENAMES = {
    "WILD TV": "NATIONAL GEOGRAPHIC WILD",   # provider mislabel; guide ID is NatGeoWild.ca
}

# Case-insensitive spelling fixes applied to PART of live channel names.
CHANNEL_NAME_REPLACEMENTS = {
    "ATLENTIC": "ATLANTIC",
    "CITY CALGARY": "CITYTV CALGARY",
}


_CHANNEL_RENAMES_UPPER = {k.upper(): v for k, v in CHANNEL_RENAMES.items()}


def tidy_name(name):
    original = str(name or "")
    result = NAME_PREFIX_RE.sub("", original, count=1).strip()
    if not result:
        return original.strip()
    for old, new in CHANNEL_NAME_REPLACEMENTS.items():
        result = re.sub(r"\b" + re.escape(old) + r"\b", new,
                        result, flags=re.I)
    for removed in CHANNEL_NAME_REMOVALS:
        result = re.sub(re.escape(removed), "", result, flags=re.I)
    result = CHANNEL_NAME_REMOVE_RE.sub("", result)
    result = result.replace("_", " ")   # "MUCH_MUSIC" -> "MUCH MUSIC"
    # Commas break some players, which cut the name at the last comma:
    # "NBC 5 (KING) SEATTLE, WA (D)" showed as just "WA (D)".
    result = re.sub(r"\s*,\s*", " ", result)
    result = re.sub(r"\s{2,}", " ", result).strip()
    result = re.sub(r"^[\s\-_|:]+|[\s\-_|:]+$", "", result).strip()
    return _CHANNEL_RENAMES_UPPER.get(result.upper(), result)


# Live channels whose NAME starts with a two-letter code ("FR: CANAL+ LIVE 1",
# "IT| ...") are dropped unless the code is listed here. This catches foreign
# channels inside groups that are otherwise kept, like "8K| SPORT ON AIR".
# RK = Roku, TV = US locals, SC = SportsCentre, NF = Netflix events. --all keeps everything.
NAME_CODES_KEEP = {"US", "CA", "UK", "EN", "TV", "RK", "SC", "NF"}
NAME_CODE_RE = re.compile(r"^\s*([A-Z]{2})\s*[:|]")


def foreign_name(name):
    m = NAME_CODE_RE.match(str(name or ""))
    return bool(m) and m.group(1) not in NAME_CODES_KEEP


# Any group containing one of these strings is hidden (case-insensitive).
# Add more strings here to hide additional groups.
HIDDEN_GROUP_SUBSTRINGS = ("TELEMUNDO NETWORK", " UNIMAS", "UNIVISION",
                           # groups made by CHANNEL_GROUP_MOVES that aren't wanted
                           "CANADA FAITH", "USA FAITH", "CANADA SHOPPING", "USA SHOPPING")

# Live channel names containing one of these complete words/phrases are removed.
# Add exact channel names to the exception set to keep them.
CHANNEL_NAME_REMOVAL_TERMS = (
    "ADDIK TV", "APTN", "BIG BROTHER", "CPAC FRENCH", "HPITV", "TELEMUNDO", "UNIVISION23", "CANAL D", "CINEPOP", "OMNI", "EVASION", "ECRAN", "FRISSON",
    "ICI MONTREAL", "ICI RDI", "ICI VANCOUVER", "LCN", "MIRACLE", "PRISE 2",
    "RDS", "SERIES", "TELE QUEBEC", "TELE TOON FRENCH", "TELEMAGINO", "TFO",
    "TSC", "TV5 QUEBEC", "TVA", "UNIS TV", "UNIVISION", "VIE", "VRAK TV",
    "VTM", "YOOPA", "Z TELE", "ZEE TV",
    # Religious (Vision TV), Spanish novela and rural (RFD-TV) channels
    "VISION", "PASIONES", "RFD TV", "RFD-TV",
    # Wes asked to drop these (2026-12-22)
    "MEGA TV", "INFOWARS", "CNC 3",
)
CHANNEL_NAME_REMOVAL_EXCEPTIONS = frozenset()

# Channels removed only when the WHOLE name matches and the provider group
# starts with one of the given prefixes - for names too short or common for
# CHANNEL_NAME_REMOVAL_TERMS (e.g. "MAX" would also catch "HBO MAX ORIGINAL 1").
CHANNEL_EXACT_REMOVALS = {
    "MAX": ("CA|",),   # Quebec French-language channel (formerly MusiMax)
    # Broken Movie Network copies; the working ones are "CRAVE n / TMN n"
    "TMN 1": ("",), "TMN 2": ("",), "TMN 3": ("",),
}


def exact_removal_rule(name, group):
    prefixes = CHANNEL_EXACT_REMOVALS.get(str(name or "").strip().upper())
    if prefixes and str(group or "").upper().startswith(prefixes):
        return f"exact name {str(name).strip().upper()}"
    return None
CHANNEL_NAME_REMOVAL_PATTERNS = tuple(
    (
        term,
        re.compile(
            r"(?<!\S)" + r"\s+".join(map(re.escape, term.split())) + r"(?!\S)",
            re.IGNORECASE,
        ),
    )
    for term in CHANNEL_NAME_REMOVAL_TERMS
)

# Additional group filters for these playlists only. Update these lists as needed.
AGGRESSIVE_FILTER_PLAYLISTS = frozenset((
    "josh.m3u", "mom.m3u", "test.m3u",
    "joshv.m3u", "momv.m3u", "testv.m3u",
))
AGGRESSIVE_FILTER_HIDDEN_GROUP_SUBSTRINGS = (
    "CANADA CBC",
    "CANADA CFL",
    "CANADA DAZN",
    "CANADA FUBO",
    "CANADA ROGERS SUPER SPORTS PACK",
    "CANADA SOCCER",
    "CANADA VICTORY",
    "CANADA WEST",
    "CANADA WHL",
    "USA 24/7",
    "USA ABC",
    "USA APPLE",
    "USA BALLY SPORTS",
    "USA B/R MAX SPORTS",
    "USA BTN+",
    "USA CBS",
    "USA CINEMANIA",
    "USA CW",
    "USA DAZN",
    "USA FIFA",
    "USA FLO",
    "USA FUBO",
    "USA FOX",
    "USA GOLF",
    "USA HBO MAX NETWORK",
    "USA HULU",
    "USA MATCHROOM",
    "USA MAX PPV",
    "USA MLB",
    "USA MILB",
    "USA MLS",
    "USA NBA",
    "USA NBC",
    "USA NCAA",
    "USA NETFLIX",
    "USA NFHS",
    "USA NFL",
    "USA NHL REPLAY",
    "USA PARAMOUNT",
    "USA PEACOCK",
    "USA ROKU",
    "USA RUGBY",
    "USA SOCCER",
    "USA SPECTRUM",
    "USA STAN",
    "USA SUPERCROSS",
    "USA TENNIS",
    "USA THE MASTERS", 
    "USA TUBI", 
    "USA UEFA",
    "USA UFC",
    "USA VIAPLAY",
    "USA WNBA",
    
)


def hidden_group(group, playlist=None):
    return _hidden_group(str(group or ""),
                         os.path.basename(str(playlist or "")).casefold())


@functools.lru_cache(maxsize=None)
def _normalized_terms(terms):
    return tuple(t for t in (normalized_group_text(term) for term in terms if term) if t)


@functools.lru_cache(maxsize=None)
def _hidden_group(group, playlist):
    # Cached: the same few hundred group names are checked for every channel.
    up = normalized_group_text(group)
    if any(term in up for term in _normalized_terms(HIDDEN_GROUP_SUBSTRINGS)):
        return True
    if playlist not in AGGRESSIVE_FILTER_PLAYLISTS:
        return False
    normalized = normalized_group_text(tidy_group(group))
    return any(term in candidate
               for term in _normalized_terms(AGGRESSIVE_FILTER_HIDDEN_GROUP_SUBSTRINGS)
               for candidate in (up, normalized))


@functools.lru_cache(maxsize=4096)
def normalized_group_text(group):
    value = unicodedata.normalize("NFKC", str(group or ""))
    value = "".join(character for character in value
                    if unicodedata.category(character) not in ("Cf", "Mn"))
    return re.sub(r"\s+", " ", value).upper()


# Replace matching text in all emitted live, movie, and series group titles.
# Add entries here to customize group names.
GROUP_REPLACEMENTS = {
    "8K|": "",
    "CA| CANADA": "CANADA",
    "CA|": "CANADA",
    "US|": "USA",
    "UK|": "UK",
    "CANADA CINEMA": "CANADA MOVIES",   # provider's "CA| CINEMA EN"
    "USA CINEMA TV SHOWS": "USA 24/7 TV SHOWS",   # one show per channel; hidden in family playlists
    "CANADA GENERAL": "CANADA ENTERTAINMENT",     # provider's "CA| GENERAL EN"; matches USA
    "USA MIAMI": "USA LOCALS",                    # Miami network stations
}

GROUP_ALIASES = {
    "CANADA ᴴᴰ/ᴿᴬᵂ ⁶⁰ᶠᵖˢ": "CANADA ENTERTAINMENT",
}

# Live channels moved into "<COUNTRY> <category>" (see MOVE_SKIP_GROUPS below
# for groups that are left alone), e.g. "HGTV" in CANADA ENTERTAINMENT -> CANADA DOCUMENTARY.
# Names match from the START of the channel name, on a whole word: "TMN" matches
# "TMN 1" but not "TMNT", and "WILD TV" never matches "MINNESOTA WILD".
# The first category that matches wins, so order matters (Movies is before
# Documentary so "LIFETIME MOVIE NETWORK" doesn't fall into "LIFETIME").
CHANNEL_GROUP_MOVES = {
    "Movies": ("AMC", "CRAVE", "CRAVE1", "CRAVE2", "CRAVE3", "CRAVE4", "TMN", "HBO",
               "MOVIETIME", "MOVIE TIME", "SUPER CHANNEL", "TCM", "IFC", "FXM", "MGM",
               "SUNDANCE", "HALLMARK MOVIES", "HALLMARK M & M", "SILVER SCREEN",
               "INDIEPLEX", "RETROPLEX", "NET MOVIES", "EL REY", "LIFETIME MOVIE",
               "SHOWTIME", "STARZ", "CINEMAX", "EPIX", "MOVIEPLEX", "THE MOVIE CHANNEL",
               "SONY MOVIE", "FX MOVIES", "SCREENPIX", "ACTION MAX", "MOREMAX", "MOVIEMAX",
               "OUTERMAX",
               # Wes moved these from ENTERTAINMENT (2026-12-22)
               "SPIKE", "PARAMOUNT", "SYFY"),
    # Sports before News so "ESPN NEWS" stays with sports.
    "Sports": ("GOLF", "NBA TV", "ONE SOCCER", "FIGHT NETWORK", "THE FIGHT NETWORK", "WFN",
               "WORLD FISHING NETWORK", "GINX ESPORTS", "ACC NETWORK", "SEC NETWORK", "MSG",
               "CHICAGO SPORTS NETWORK", "TVG", "RED BULL TV", "RALLY TV", "MAV TV",
               "MOTORTREND", "OUTDOOR CHANNEL", "PURSUIT CHANNEL", "WIRED2FISH",
               "COWBOY CHANNEL", "OUTSIDE TV", "SPACE CITY", "ESPN", "FOX SPORTS", "FOX SPORTSTIME",
               "FOX SOCCER", "NBC SPORTS", "NBC GOLF", "NBC SN", "CBS SPORTS", "CSN",
               "FANDUEL", "SPORTSNET", "SPECTRUM SPORTSNET", "TSN", "BEIN", "NFL NETWORK",
               "MLB NETWORK", "NHL NETWORK", "BIG TEN", "PAC 12", "TENNIS", "WILLOW", "NESN",
               "YES NETWORK", "SPORTSMAN", "OLYMPIC CHANNEL"),
    # Anything with the word NEWS in it lands here too (e.g. "CBC WINDSOR NEWS").
    "News": ("CNBC", "CNN", "CP24", "CPAC", "HLN", "MSNBC", "FOX NEWS", "FOX BUSINESS", "BNN",
             "BUSINESS NEWS NETWORK", "CBC NEWS", "CTV NEWS", "GLOBAL NEWS", "CITY NEWS",
             "ABC NEWS", "CBS NEWS", "LIVENOW", "BLOOMBERG", "C-SPAN", "AL JAZEERA",
             "WEATHER NETWORK", "THE WEATHER CHANNEL", "CHEDDAR", "LOCAL NOW",
             "REAL AMERICA'S VOICE", "BLAZE TV", "NEWSMAX", "BBC WORLD",
             re.compile(r"(?<![A-Z0-9])NEWS(?![A-Z0-9])")),
    "Crime": ("CRIME", "INVESTIGATION DISCOVERY", "ID INVESTIGATION", "COURT TV",
              "LAW & CRIME", "JUSTICE CENTRAL", "OXYGEN"),
    "Documentary": ("A&E", "A & E", "DISCOVERY", "DISCOVERY+", "HISTORY", "HISTORY2",
                    "HISTORIA", "H2", "AHC", "NATIONAL GEOGRAPHIC", "NAT GEO", "ANIMAL PLANET",
                    "BBC EARTH", "BBC FIRST", "WILD TV", "CTV WILD", "CTV NATURE",
                    "SMITHSONIAN", "DOCUMENTARY", "RT DOCUMENTARY", "DESTINATION AMERICA",
                    "MILITARY HISTORY", "AMERICA HEROES"),
    # Drama/entertainment channels: back to the country's general group
    # (CANADA ENTERTAINMENT / USA ENTERTAINMENT) wherever the provider filed them.
    "General": ("LIFETIME", "ABC SPARK", "FOX SOUL", "FX", "FXX", "SHOWCASE", "ADULT SWIM",
                "CTV DRAMA", "CTV COMEDY", "CTV SCIFI", "CTV LIFE", "FETV", "START TV",
                "INSP", "BYU TV"),
    "Lifestyle": ("HGTV", "FOOD NETWORK", "COOKING", "THE COOKING CHANNEL", "DIY", "TLC",
                  "TRAVEL", "W NETWORK", "W-NETWORK", "SLICE", "GUSTO", "MAKEFUL",
                  "COTTAGE LIFE", "DTOUR", "MAGNOLIA", "TASTEMADE", "FASHION ONE",
                  "RIDE TV"),
    "Kids": ("CARTOON NETWORK", "DISNEY", "NICK", "NICKELODEON", "TEEN NICK", "FAMILY",
             "TREEHOUSE", "TREE HOUSE", "YTV", "TELE TOON", "TELETOON", "KNOWLEDGE KIDS",
             "LUDIKIDS", "PBS KIDS", "BOOMERANG", "BABY FIRST", "BABY TV"),
    "Music": ("MTV", "MUCH", "MUCH MUSIC", "MUCH_MUSIC", "CMT", "VH 1", "VH1", "BET JAMS",
              "BET SOUL", "MUSIC CHOICE", "AXS TV", "REVOLT", "STINGRAY", "BEST HITS RADIO",
              "CJWV", "FUSE", "BET GOSPEL"),
    # Faith and Shopping groups are hidden (see HIDDEN_GROUP_SUBSTRINGS), so
    # anything listed here is dropped from every playlist.
    "Faith": ("DAYSTAR", "TBN", "EWTN", "HOPE CHANNEL", "GREAT AMERICAN FAITH",
              "THE VICTORY CHANNEL"),
    "Shopping": ("HSN", "QVC", "SHOP LC", "SHOPPING", "TSC", "JEWELRY TV"),
    "24/7": ("24/7", "PETER GRIFFIN 24H"),
    # US network stations (national feeds and local affiliates).
    "ABC": ("ABC",),
    "CBS": ("CBS",),
    "NBC": ("NBC",),
    "FOX": ("FOX",),
    "CW": ("CW",),
    # Canadian local stations.
    "Locals": ("CBC", "CTV", "CTV2", "GLOBAL", "GLLOBL", "CITY TV", "CITYTV", "CHCH", "NTV",
               "YES TV", "TVO", "OMNI"),
    # Other US local / independent stations ("(WCTX)"-style call signs).
    "US Locals": ("PBS", "KTLA", "WGN", "WGN9", "WSBK", "MY 9", "MYTV", "KUHT",
                  re.compile(r"\([KW][A-Z]{2,3}\)")),
}

# Where a moved channel lands when it shouldn't be "<COUNTRY> <CATEGORY>":
# the provider already has that group under a longer name, or the category
# doesn't make sense for that country.
MOVE_TARGETS = {
    # Crime and Lifestyle share the Documentary group (fewer groups)
    "CANADA CRIME": "CANADA DOCUMENTARY",
    "CANADA LIFESTYLE": "CANADA DOCUMENTARY",
    "USA CRIME": "USA DOCUMENTARY",
    "USA LIFESTYLE": "USA DOCUMENTARY",
    "USA NEWS": "USA NEWS ᴴᴰ/ᴿᴬᵂ ⁶⁰ᶠᵖˢ",
    "USA MOVIES": "USA MOVIES ᴴᴰ/ᴿᴬᵂ ⁶⁰ᶠᵖˢ",
    "USA KIDS": "USA KIDS ᴴᴰ/ᴿᴬᵂ ⁶⁰ᶠᵖˢ",
    "USA SPORTS": "USA SPORT ᴴᴰ/ᴿᴬᵂ ⁶⁰ᶠᵖˢ",
    "USA GENERAL": "USA ENTERTAINMENT ᴴᴰ/ᴿᴬᵂ ⁶⁰ᶠᵖˢ",
    "USA 24/7": "USA 24/7 CLASSIC SHOWS ᴿᴬᵂ ⁶⁰ᶠᵖˢ",
    "USA ABC": "USA ABC ᴴᴰ/ᴿᴬᵂ ⁶⁰ᶠᵖˢ",
    "USA CBS": "USA CBS ᴴᴰ/ᴿᴬᵂ ⁶⁰ᶠᵖˢ",
    "USA NBC": "USA NBC ᴴᴰ/ᴿᴬᵂ ⁶⁰ᶠᵖˢ",
    "USA FOX": "USA FOX ᴴᴰ/ᴿᴬᵂ ⁶⁰ᶠᵖˢ",
    "USA CW": "USA CW ᴴᴰ/ᴿᴬᵂ ⁶⁰ᶠᵖˢ",
    "USA US LOCALS": "USA LOCALS",
    "CANADA GENERAL": "CANADA ENTERTAINMENT",
    # US networks/stations carried on Canadian cable stay in CANADA ENTERTAINMENT
    "CANADA ABC": "CANADA ENTERTAINMENT",
    "CANADA CBS": "CANADA ENTERTAINMENT",
    "CANADA NBC": "CANADA ENTERTAINMENT",
    "CANADA FOX": "CANADA ENTERTAINMENT",
    "CANADA CW": "CANADA ENTERTAINMENT",
    "CANADA US LOCALS": "CANADA ENTERTAINMENT",
    "CANADA 24/7": "CANADA ENTERTAINMENT",
}

_MOVE_PATTERNS = tuple(
    (suffix, tuple(
        (prefix.search if isinstance(prefix, re.Pattern) else
         re.compile(re.escape(prefix.upper()) + r"(?=$|[^A-Z0-9])").match)
        for prefix in prefixes))
    for suffix, prefixes in CHANNEL_GROUP_MOVES.items()
)


# ---------------------------------------------------------------- display clean-up
# Provider decorations written in superscript letters. Quality tags are dropped
# ("ᴴᴰ/ᴿᴬᵂ", "⁶⁰ᶠᵖˢ", "⁸ᴷ"); tags that tell channels apart are turned into plain
# text ("⁽ᴮᴷ⁾" -> "(BK)" backup feed, "ⱽᴵᴾ" -> "VIP", "ᵁᴴᴰ" -> "UHD").
DECORATIONS_DROPPED = {"HD", "RAW", "HD/RAW", "60FPS", "SD", "FHD", "8K", "4K"}


def _plain_letter(c):
    # Small-capital letters such as "Ɪ" survive NFKC; map them to A-Z.
    if c.isascii():
        return c
    m = re.search(r"SMALL CAPITAL ([A-Z])$", unicodedata.name(c, ""))
    return m.group(1) if m else c


def strip_decorations(text, keep_tags=False):
    """keep_tags=True turns dropped tags into plain text ("ᴴᴰ" -> "HD") instead."""
    words = []
    for word in str(text or "").split():
        plain = unicodedata.normalize("NFKC", word)
        plain = "".join(_plain_letter(c) for c in plain
                        if unicodedata.category(c) not in ("Cf", "Mn"))
        if plain != word:                     # had superscripts / invisible characters
            plain = plain.upper()
            if not plain or (plain.strip("()") in DECORATIONS_DROPPED and not keep_tags):
                continue
            word = plain
        elif re.fullmatch(r"\d{3,4}P", word, re.I) and not keep_tags:   # "3840P" after "ᵁᴴᴰ"
            continue
        words.append(word)
    return " ".join(words) or str(text or "").strip()


def normalize_group(group):
    value = str(group or "").strip()
    for alias, normalized in GROUP_ALIASES.items():
        if value.casefold() == alias.casefold():
            return normalized
    return value or group


def tidy_group(group):
    # "CA| GENERAL EN" -> "CA| GENERAL"
    result = re.sub(r"\s+EN\s*$", "", str(normalize_group(group) or ""), flags=re.I).strip()
    for old, new in GROUP_REPLACEMENTS.items():
        result = result.replace(old, new)
    return result or group


# Picks from the big US network groups (USA ABC/CBS/NBC/FOX/CW) moved into
# USA LOCALS, so they also show in the family playlists (which hide the full
# network groups). A channel is picked if its name contains one of the
# markets or call signs, or is one of the national feeds - unless it's a
# news or sports stream. Detroit/Buffalo are the stations Ontario cable has
# always carried; New York, Chicago, Los Angeles and Seattle give Eastern,
# Central and Pacific time zones.
USA_LOCALS_FROM_GROUPS = ("USA ABC", "USA CBS", "USA NBC", "USA FOX", "USA CW")
USA_LOCALS_MARKETS = ("DETROIT", "BUFFALO", "NEW YORK", "CHICAGO", "LOS ANGELES", "SEATTLE")
USA_LOCALS_CALL_SIGNS = (
    "WXYZ", "WWJ", "WJBK", "WDIV", "WKBD",             # Detroit
    "WKBW", "WIVB", "WUTV", "WGRZ", "WNLO",             # Buffalo
    "WABC", "WCBS", "WNYW", "WNBC", "WPIX",             # New York
    "WLS", "WBBM", "WFLD", "WMAQ", "WGN",               # Chicago
    "KABC", "KCBS", "KTTV", "KNBC", "KTLA",             # Los Angeles
    "KOMO", "KIRO", "KCPQ", "KING", "KSTW",             # Seattle
    "KGNS", "WSBK",                                     # Laredo, Boston (Wes asked)
)
USA_LOCALS_OTHER_NAMES = ("ABC (EAST)", "CBS", "CW", "CW PIX 11")   # national feeds
USA_LOCALS_SKIP_WORDS = ("NEWS", "SPORTS", "SPORT", "GOLF", "WEATHER")


def usa_local_pick(name, tidied_group):
    group = normalized_group_text(tidied_group)
    if "PPV" in group or not group.startswith(USA_LOCALS_FROM_GROUPS):
        return False
    upper = str(name or "").strip().upper()
    words = set(re.split(r"[^A-Z0-9]+", upper))
    if words & set(USA_LOCALS_SKIP_WORDS):
        return False
    return (upper in USA_LOCALS_OTHER_NAMES
            or any(market in upper for market in USA_LOCALS_MARKETS)
            or any(f"({sign})" in upper for sign in USA_LOCALS_CALL_SIGNS))


# Moves apply to every USA/CANADA group EXCEPT groups that are one service's or
# network's own line-up, so e.g. HBO MAX NETWORK, PRIME and ROKU stay intact and
# local affiliates stay in USA ABC/CBS/NBC/FOX/CW. A group is skipped if its
# name contains any of these words (whole words, case-insensitive).
MOVE_SKIP_GROUPS = ("PPV", "24/7", "PRIME", "ROKU", "AT&T", "TUBI", "PEACOCK", "HULU",
                    "HBO MAX", "NETFLIX", "DISNEY+", "PARAMOUNT+", "CINEMANIA", "SPECTRUM",
                    "MIAMI", "ABC", "CBS", "NBC", "FOX", "CW", "TV", "REPLAY", "VIP",
                    "TSN SPORT", "SUPER SPORTS PACK", "LOCALS")
_MOVE_SKIP_RE = re.compile(
    r"(?<![A-Z0-9])(?:%s)(?![A-Z0-9])" % "|".join(map(re.escape, MOVE_SKIP_GROUPS)))


def move_channel_group(name, group):
    normalized_group = tidy_group(group)
    country = re.match(r"^\s*(USA|CANADA)(?=\s|$)", str(normalized_group), re.I)
    if not country:
        return normalized_group
    if country.group(1).upper() == "USA" and usa_local_pick(name, normalized_group):
        return "USA LOCALS"
    if _MOVE_SKIP_RE.search(normalized_group_text(normalized_group)):
        return normalized_group

    channel_name = str(name or "").strip().upper()
    for suffix, patterns in _MOVE_PATTERNS:
        if any(test(channel_name) for test in patterns):
            target = country.group(1).upper() + " " + suffix
            return MOVE_TARGETS.get(target.upper(), target)
    return normalized_group


# ---------------------------------------------------------------- filters
# Words in a group/category name that identify each country.
COUNTRY_TOKENS = {
    "us": {"US", "USA"},
    "ca": {"CA", "CAN", "CANADA", "CANADIAN"},
    "uk": {"UK", "GB", "GBR", "BRITISH", "ENGLAND", "SCOTLAND", "WALES"},
}
COUNTRY_PHRASES = {
    "us": ["UNITED STATES", "AMERICAN"],
    "uk": ["UNITED KINGDOM", "GREAT BRITAIN"],
}
# Groups tagged with these are always dropped, even sports (--exclude to change)
EXCLUDE_TOKENS = {
    "ar": {"AR", "ARA", "ARAB", "ARABIC", "ARABIA", "عربي"},
    "it": {"IT", "ITA", "ITALY", "ITALIA", "ITALIAN"},
    "be": {"BE", "BEL", "BELGIUM", "BELGIQUE", "BELGIE"},
    "uk": {"UK", "GB", "GBR"},
}
# Group name prefixes dropped by default (edit this list to change it)
DEFAULT_EXCLUDE = ("ar,br,mx,cr,id,kr,asia,wt,ku,tr,nz,au,al,is,fi,no,dk,se,pl,"
                   "ch,pt,es,fr,it,be,nl,at,de,ts,ie,gr,hr")
# Movie/series categories are an allow-list: only names starting with one of
# these words are kept (your provider names foreign ones "ESPAÑA SERIES",
# "FRANCE ANIME", "DE - ACTION", ...). Add a word here to keep more.
VOD_ALLOW = ["ENGLISH", "EN", "US", "USA", "UK", "CANADA", "CA",
             "AMAZON", "APPLE", "APPLE+", "DISNEY", "DISNEY+", "DISCOVERY", "DISCOVERY+",
             "HBO", "MAX", "MARVEL", "NETFLIX", "NICKELODEON", "PARAMOUNT", "PARAMOUNT+",
             "PEACOCK", "SHOWTIME", "SKY", "HULU", "STARZ", "AMC", "BBC", "CRAVE",
             "CRUNCHYROLL", "FIFA+", "DREAMWORKS", "UNIVERSAL", "PIXAR", "JAMES",
             "TOP", "SOCCER", "WWE", "UFC"]
# ...unless the name also contains one of these (foreign versions of those brands)
VOD_DENY = ["MENA", "ARABIA", "ARABIC", "ASIA", "(TR)", "(FR)", "(NL)", "(DE)",
            "(ES)", "(IT)", "(PT)", "(AR)"]
# Groups containing any of these words anywhere are also dropped
EXCLUDE_WORDS = {"UKRAINE", "UKRAINIAN"}
SPORTS_WORDS = ["SPORT", "NFL", "NBA", "NHL", "MLB", "MLS", "NCAA", "UFC", "PPV",
                "ESPN", "DAZN", "F1", "FORMULA", "GOLF", "TENNIS", "SOCCER",
                "FOOTBALL", "BOXING", "WWE", "RUGBY", "CRICKET", "RACING"]
ADULT_WORDS = ["ADULT", "XXX", "18+", "+18", "PORN", "EROTIC", "PLAYBOY", "HUSTLER",
               "BRAZZERS", "PENTHOUSE", "VIVID", "REDLIGHT", "SEXY", "NSFW",
               "FOR ADULTS", "XXL", "HOT CLUB", "DORCEL", "BLUE HUSTLER", "ONLYFANS"]


def tokens(text):
    return set(re.split(r"[^A-Z0-9+]+", str(text).upper())) - {""}


def is_adult(*texts, flag=None):
    if str(flag) == "1":
        return True
    for t in texts:
        up = re.sub(r"ADULT[\s\-_]*SWIM", "", str(t or "").upper())  # cartoon channel, not adult
        toks = tokens(up)
        for w in ADULT_WORDS:
            if (" " in w and w in up) or w in toks or (w in ("XXX", "PORN", "ADULT") and w in up):
                return True
    return False


def is_sports(group):
    up = str(group or "").upper()
    toks = tokens(up)
    return any(w in up if w == "SPORT" else w in toks for w in SPORTS_WORDS)


def country_of(group, wanted):
    up = str(group or "").upper()
    toks = tokens(up)
    for c in wanted:
        if toks & COUNTRY_TOKENS.get(c, {c.upper()}):
            return True
        if any(p in up for p in COUNTRY_PHRASES.get(c, [])):
            return True
    return False


def excluded(group, codes):
    # Look only at the first word of the group name, e.g. "FR| SPORTS" -> "FR"
    words = [w for w in re.split(r"[^\w+]+", str(group or "").upper()) if w]
    if not words:
        return False
    if EXCLUDE_WORDS & set(words):
        return True
    first = words[0]
    return any(first in EXCLUDE_TOKENS.get(c, {c.upper()}) for c in codes)


def is_french_canada(group):
    # Canadian French groups, e.g. "CA| GENERAL FR", "CA| SPORTS FR"
    words = [w for w in re.split(r"[^\w+]+", str(group or "").upper()) if w]
    return len(words) > 1 and words[0] in COUNTRY_TOKENS["ca"] and words[-1] == "FR"


def is_separator(name):
    # Dummy "##### US NEWS #####" style entries some providers include
    s = str(name or "").strip()
    return not s or bool(re.match(r"^[#\-=*~_|.\s]{3,}", s)) or bool(re.search(r"[#=*~]{3,}\s*$", s))


def channel_name_removal_rule(name):
    channel_name = str(name or "").strip()
    if channel_name.casefold() in {
        exception.casefold() for exception in CHANNEL_NAME_REMOVAL_EXCEPTIONS
    }:
        return None
    for term, pattern in CHANNEL_NAME_REMOVAL_PATTERNS:
        if pattern.search(channel_name):
            return term
    return None


def write_removed_channels_report(report_path, playlist, removed_channels, reset=False):
    report_exists = os.path.exists(report_path)
    write_header = reset or not report_exists or os.path.getsize(report_path) == 0
    mode = "w" if reset else "a"
    with open(report_path, mode, encoding="utf-8", newline="") as report:
        writer = csv.writer(report)
        if write_header:
            writer.writerow(("playlist", "channel_name", "group_title", "matched_rule"))
        writer.writerows(
            (os.path.basename(playlist), name, group, rule)
            for name, group, rule in removed_channels
        )


def cat_map(base, user, pw, action):
    try:
        return {
            str(c["category_id"]): normalize_group(c["category_name"])
            for c in api(base, user, pw, action) or []
        }
    except Exception:
        return {}


def main():
    p = argparse.ArgumentParser(description="Xtream Codes login -> M3U playlist")
    p.add_argument("server", help="Server URL, e.g. http://provider.com:8080")
    p.add_argument("username")
    p.add_argument("password")
    p.add_argument("-o", "--output", default="playlist.m3u")
    p.add_argument("--removed-channels-report",
                   help="Append removed live channels to a CSV report")
    p.add_argument("--reset-removed-channels-report", action="store_true",
                   help=argparse.SUPPRESS)
    p.add_argument("--format", choices=["ts", "m3u8"], default="ts",
                   help="Live stream format (default ts; try m3u8 if streams won't play)")
    p.add_argument("--movies", action="store_true", help="Include movies (VOD)")
    p.add_argument("--series", action="store_true",
                   help="Include TV series episodes (slow: one request per show)")
    p.add_argument("--countries", default="us,ca,uk",
                   help="Live TV countries to keep, comma-separated (default us,ca,uk)")
    p.add_argument("--no-sports", action="store_true",
                   help="Don't keep sports groups from other countries")
    p.add_argument("--all", action="store_true",
                   help="Keep every country (adult content is still removed)")
    p.add_argument("--exclude", default=DEFAULT_EXCLUDE,
                   help="Group prefixes to always drop, even sports, comma-separated")
    p.add_argument("--no-uk", action="store_true",
                   help="Remove all UK groups, including UK sports")
    p.add_argument("--workers", type=int, default=10,
                   help="Series shows fetched at once (default 10; lower it if the provider complains)")
    p.add_argument("--vod-all", action="store_true",
                   help="Keep movie/series categories from every language")
    p.add_argument("--keep-adult", action="store_true",
                   help="Don't remove adult channels, movies and series")
    p.add_argument("--single", action="store_true",
                   help="Put everything in one .m3u instead of separate movies/series/adult files")
    p.add_argument("--max-mb", type=float, default=95,
                   help="Split any .m3u bigger than this into _part2, _part3... (default 95; GitHub's limit is 100)")
    p.add_argument("--list-categories", action="store_true",
                   help="Save all category names to categories.txt (KEEP/DROP) and stop")
    p.add_argument("--epg-file", default="EPG.xml", help="Where to save the TV guide (default EPG.xml)")
    p.add_argument("--raw-epg-file",
                   help="Also save the unfiltered vendor XMLTV feed to this file")
    p.add_argument("--no-epg", action="store_true", help="Don't download the TV guide")
    a = p.parse_args()
    if a.raw_epg_file and a.no_epg:
        p.error("--raw-epg-file cannot be used with --no-epg")
    if a.reset_removed_channels_report and not a.removed_channels_report:
        p.error("--reset-removed-channels-report requires --removed-channels-report")

    def adult(group):
        # Adult categories are removed; channel/movie/show names are never checked,
        # so e.g. "Dirty Sexy Money" in a normal category is kept
        return False if a.keep_adult else is_adult(group)
    wanted = [c.strip().lower() for c in a.countries.split(",") if c.strip()]
    drop = [c.strip().lower() for c in a.exclude.split(",") if c.strip()]
    if a.no_uk:
        wanted = [c for c in wanted if c != "uk"]
        drop.append("uk")

    def keep_live(group):
        if hidden_group(group, a.output) or excluded(group, drop) or is_french_canada(group):
            return False
        if a.all:
            return True
        return country_of(group, wanted) or (not a.no_sports and is_sports(group))

    allow = {w.upper() for w in VOD_ALLOW}

    def keep_vod(group):
        # Movie/series categories: keep only VOD_ALLOW names, minus VOD_DENY
        up = str(group or "").upper()
        if hidden_group(group, a.output):
            return False
        if is_adult(group):
            return a.keep_adult  # adult categories: only with --keep-adult
        if a.all or a.vod_all:
            return True
        if any(w in up for w in VOD_DENY):
            return False
        first = (re.split(r"[\s\-|:]+", up.strip()) or [""])[0]
        return first in allow

    base = a.server.rstrip("/")
    if not base.startswith("http"):
        base = "http://" + base
    u, pw = a.username, a.password

    # Check the login
    info = api(base, u, pw)
    ui = info.get("user_info", {}) if isinstance(info, dict) else {}
    if str(ui.get("auth")) != "1":
        sys.exit("Login failed - check the server URL, username and password.")
    print(f"Logged in. Status: {ui.get('status')}")
    print(f"Expires: {format_expiry(ui.get('exp_date'))}")

    if a.list_categories:
        out = []
        for title, action, keep in (("LIVE", "get_live_categories", keep_live),
                                    ("MOVIES", "get_vod_categories", keep_vod),
                                    ("SERIES", "get_series_categories", keep_vod)):
            cats = cat_map(base, u, pw, action)
            kept = sum(1 for g in cats.values() if keep(g))
            out.append(f"===== {title}: keeping {kept} of {len(cats)}")
            out += [f"{'KEEP' if keep(g) else 'DROP'}  {g}" for g in sorted(cats.values(), key=str.upper)]
            out.append("")
            print(f"{title}: keeping {kept} of {len(cats)} categories")
        with open("categories.txt", "w", encoding="utf-8") as f:
            f.write("\n".join(out))
        print("Saved categories.txt")
        return

    lines = ["#EXTM3U"]          # live TV
    movie_lines = ["#EXTM3U"]
    series_lines = ["#EXTM3U"]
    adult_lines = ["#EXTM3U"]    # only filled with --keep-adult
    movie_tag = series_tag = ""  # group prefix, only needed when everything shares one file
    if a.single:                 # everything into the one file
        movie_lines = series_lines = adult_lines = lines
        movie_tag, series_tag = "Movies: ", "Series: "
    q = urllib.parse.quote
    U, P = q(u, safe=""), q(pw, safe="")

    # Live TV
    cats = cat_map(base, u, pw, "get_live_categories")
    live = api(base, u, pw, "get_live_streams") or []
    kept, seen, epg_ids, game_chans = 0, set(), set(), []
    removed_channels = []
    foreign = 0
    game_groups = {g.upper(): label for g, label in GAME_EPG_GROUPS.items()}
    for s in live:
        name = clean(s.get("name"))
        group = cats.get(str(s.get("category_id")), "Live")
        matching_rule = channel_name_removal_rule(name)
        if matching_rule:
            removed_channels.append((name, group, matching_rule))
            continue
        if hidden_group(group, a.output):
            continue
        if adult(group):  # adult filtering looks at the category only
            continue
        if is_separator(name):
            continue
        if not a.all and (foreign_name(name) or foreign_name(tidy_name(name))):  # "FR: ...", "IT| ..." etc.
            foreign += 1
            continue
        if not keep_live(group) and not (a.keep_adult and is_adult(group)):
            continue
        key = (group.lower(), name.lower())
        if key in seen:  # drop exact duplicates
            continue
        seen.add(key)
        tvg_id = s.get("epg_channel_id")
        show = tidy_name(name)
        if group.upper() in game_groups:  # guide made from the channel name
            tvg_id = f"game.{s['stream_id']}"
            game_chans.append((tvg_id, show, s.get("stream_icon"), game_groups[group.upper()]))
        out = adult_lines if is_adult(group) else lines
        out.append(extinf(show, move_channel_group(show, group), s.get("stream_icon"), tvg_id))
        out.append(f"{base}/live/{U}/{P}/{s['stream_id']}.{a.format}")
        if s.get("epg_channel_id") and tvg_id == s.get("epg_channel_id"):
            epg_ids.add(str(s["epg_channel_id"]).lower())
        kept += 1
    print(f"Live channels: kept {kept} of {len(live)}"
          + (f" ({foreign} foreign-prefixed channels dropped)" if foreign else ""))

    # Movies
    if a.movies:
        cats = cat_map(base, u, pw, "get_vod_categories")
        vod = api(base, u, pw, "get_vod_streams") or []
        kept = 0
        good = {cid for cid, g in cats.items() if keep_vod(g)}
        print(f"Movie categories: keeping {len(good)} of {len(cats)}")
        for s in vod:
            cid = str(s.get("category_id"))
            group = cats.get(cid, "Other")
            if cats and cid not in good:
                continue
            if adult(group):
                continue
            ext = s.get("container_extension") or "mp4"
            out = adult_lines if is_adult(group) else movie_lines
            out.append(extinf(s.get("name"), movie_tag + tidy_group(group), s.get("stream_icon")))
            out.append(f"{base}/movie/{U}/{P}/{s['stream_id']}.{ext}")
            kept += 1
        print(f"Movies: kept {kept} of {len(vod)}")

    # Series
    if a.series:
        cats = cat_map(base, u, pw, "get_series_categories")
        shows = api(base, u, pw, "get_series") or []
        good = {cid for cid, g in cats.items() if keep_vod(g)}
        print(f"Series categories: keeping {len(good)} of {len(cats)}")
        # Filter first, so we only ask for episodes of shows we keep
        wanted_shows = [sh for sh in shows
                        if (not cats or str(sh.get("category_id")) in good)
                        and not adult(cats.get(str(sh.get("category_id")), ""))]
        print(f"Series: fetching episodes for {len(wanted_shows)} of {len(shows)} shows "
              f"({a.workers} at a time)")

        def fetch(show):
            for attempt in range(2):  # one retry on a hiccup
                try:
                    return api(base, u, pw, "get_series_info", series_id=show["series_id"])
                except Exception:
                    pass
            return None

        count = failed = 0
        with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, a.workers)) as pool:
            for i, (show, detail) in enumerate(zip(wanted_shows, pool.map(fetch, wanted_shows)), 1):
                if i % 25 == 0 or i == len(wanted_shows):
                    print(f"\rSeries {i}/{len(wanted_shows)}", end="", flush=True)
                if not isinstance(detail, dict):
                    failed += 1
                    continue
                cat_name = cats.get(str(show.get("category_id")), "Other")
                group = series_tag + tidy_group(cat_name)
                out = adult_lines if is_adult(cat_name) else series_lines
                eps = detail.get("episodes") or {}
                if isinstance(eps, list):  # some panels return a list instead of a dict
                    eps = {str(n): e for n, e in enumerate(eps)}
                for season, items in eps.items():
                    for e in items or []:
                        try:
                            title = (f"{show.get('name')} S{int(e.get('season', season) or 0):02d}"
                                     f"E{int(e.get('episode_num') or 0):02d}")
                        except (TypeError, ValueError):
                            title = f"{show.get('name')} {e.get('title') or ''}".strip()
                        ext = e.get("container_extension") or "mp4"
                        out.append(extinf(title, group, show.get("cover")))
                        out.append(f"{base}/series/{U}/{P}/{e['id']}.{ext}")
                        count += 1
        print(f"\nSeries episodes: {count}" + (f" ({failed} shows failed to load)" if failed else ""))

    limit = int(a.max_mb * 1024 * 1024)

    def save_m3u(path, blocks):
        """Write blocks (lists of lines kept together) to path, splitting into
        path_part2, path_part3... so no file is bigger than --max-mb."""
        root, ext = os.path.splitext(path)
        parts, cur, size = [], [], 0
        for b in blocks:
            bsize = sum(len(x.encode("utf-8")) + 1 for x in b)
            if cur and size + bsize > limit:
                parts.append(cur)
                cur, size = [], 0
            cur.append(b)
            size += bsize
        parts.append(cur)
        for n, part in enumerate(parts, 1):
            name = path if n == 1 else f"{root}_part{n}{ext}"
            entries = sum(len(b) for b in part) // 2
            with open(name, "w", encoding="utf-8") as f:
                f.write("#EXTM3U\n")
                for b in part:
                    f.write("\n".join(b) + "\n")
            print(f"Saved {name} ({entries} entries, {os.path.getsize(name) / 1048576:.1f} MB)")

    def pairs(items):  # ["#EXTM3U", info, url, info, url...] -> [[info, url], ...]
        return [items[i:i + 2] for i in range(1, len(items), 2)]

    stem, ext = os.path.splitext(a.output)
    ext = ext or ".m3u"
    save_m3u(a.output, pairs(lines))
    if not a.single:
        if a.movies:
            save_m3u(f"{stem}_movies{ext}", pairs(movie_lines))
        if a.series:
            save_m3u(f"{stem}_series{ext}", pairs(series_lines))
        if a.keep_adult:
            save_m3u(f"{stem}_adult{ext}", pairs(adult_lines))

    if a.removed_channels_report:
        try:
            write_removed_channels_report(
                a.removed_channels_report,
                a.output,
                removed_channels,
                reset=a.reset_removed_channels_report,
            )
        except OSError as error:
            p.exit(1, f"Could not write removed-channels report: {error}\n")
        print(f"Removed {len(removed_channels)} live channel(s); report: {a.removed_channels_report}")

    # TV guide
    if not a.no_epg:
        print("Downloading TV guide...")
        saved = False
        for attempt in range(4):  # initial attempt plus 3 retries
            try:
                chans, progs = save_epg(
                    base, u, pw, epg_ids, a.epg_file, game_chans, a.raw_epg_file
                )
                print(f"Saved {a.epg_file} ({chans} channels, {progs} programmes)")
                if a.raw_epg_file:
                    print(f"Saved unfiltered vendor guide to {a.raw_epg_file}")
                saved = True
                break
            except urllib.error.HTTPError as e:
                if e.code != 502:
                    print(f"Couldn't save the TV guide: {e}")
                    break
                if attempt == 3:
                    print("TV guide still returned HTTP 502 after 3 retries; continuing without updating it.")
                    break
                print(f"TV guide returned HTTP 502. Retry {attempt + 1}/3 in 5 minutes...")
                time.sleep(300)
            except Exception as e:
                print(f"Couldn't save the TV guide: {e}")
                break
        if not saved and os.path.exists(a.epg_file + ".tmp"):
            os.remove(a.epg_file + ".tmp")
        if not saved and a.raw_epg_file:
            p.exit(1, f"Could not save required raw vendor guide: {a.raw_epg_file}\n")
    print(f"EPG guide URL: {base}/xmltv.php?username={U}&password={P}")


if __name__ == "__main__":
    main()
