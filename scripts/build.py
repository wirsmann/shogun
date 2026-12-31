#!/usr/bin/env python3
"""
build.py - one run builds every playlist and the combined TV guide.

    python scripts/build.py                 build everything, copy to the web root
    python scripts/build.py --no-publish    build into the repo folder only
    python scripts/build.py --epg-report    also write work/WebGrabDuplicates.csv

How it works
  1. Download the live channel list ONCE, from the Main account (Mainv only
     if Main fails). Every account has the same catalogue and stream ids, so
     all playlists, VPN ones included, reuse that download and only swap in
     their own server and login. No other account is contacted.
  2. Filter it into the baseline (strong.m3u, unedited).
  3. For each playlist in PLAYLISTS: apply the extra "family" filters if the
     name is in Xtream2m3u.AGGRESSIVE_FILTER_PLAYLISTS, apply edits.json,
     write it with that account's login in the stream URLs.
  4. Build EPG.xml: extra listings from epg_mappings.json first (see
     epg_extra.py; they replace WebGrab for those channels), then WebGrab
     guides, then the generated sports/PPV
     event listings, then (optionally) the vendor's guide for anything
     WebGrab doesn't cover. Duplicates and broken entries are dropped.

Filters and name clean-up still live in Xtream2m3u.py; Channel Studio edits
are still read from edits.json. Logins come from config/accounts.csv
(Name,Server,User,Pass - any other columns are ignored).

Expiry reminder: Main's expiry is logged in a banner at the start and end of
each run. At EXPIRY_EMAIL_DAYS or fewer days left an email is sent once, if
config/email.json exists (git-ignored, never commit it):
    {"from": "you@gmail.com", "to": "you@gmail.com", "app_password": "abcdabcdabcdabcd"}

Only uses the Python standard library.
"""
import argparse
import concurrent.futures
import csv
import email.message
import glob
import gzip
import json
import os
import re
import shutil
import smtplib
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import Xtream2m3u as X
import epg_extra
import favorites as FAV
import auto_ids
import local_names
import apply_playlist_config as APC

HERE = Path(__file__).resolve().parent      # scripts/
ROOT = HERE.parent                          # repo root: playlists, EPG.xml, edits.json
WORK = ROOT / "work"                        # caches and reports, not pushed to GitHub

# ------------------------------------------------------------------ settings
# playlist file -> account Name in accounts.csv.
# josh/mom/test get the extra group filters because they are listed in
# AGGRESSIVE_FILTER_PLAYLISTS in Xtream2m3u.py; wes.m3u does not.
PLAYLISTS = {
    "wes.m3u": "Main",
    "test.m3u": "Main",
    "josh.m3u": "Josh",
    "mom.m3u": "Mom",
}
VPN_PLAYLISTS = {
    "wesv.m3u": "Mainv",
    "testv.m3u": "Mainv",
    "joshv.m3u": "Joshv",
    "momv.m3u": "Momv",
}
MAIN_ACCOUNT = "Main"
# Extra playlist holding only the #FAVS entries of FAVS_SOURCE (None to stop writing it)
FAVS_PLAYLIST = "favs.m3u"
FAVS_SOURCE = "wesv.m3u"         # VPN links
BASELINE = "strong.m3u"            # unedited Main playlist; set to None to stop writing it
VPN_BASELINE = "strongv.m3u"       # unedited Mainv playlist
ACCOUNTS_FILE = ROOT / "config" / "accounts.csv"
EDITS_FILE = ROOT / "edits.json"
REMOVED_REPORT = WORK / "removed_channels.csv"
ACCOUNT_INFO_FILE = WORK / "account_info.json"   # Main's expiry, checked once a day
ACCOUNT_CHECK_HOURS = 24
EMAIL_FILE = ROOT / "config" / "email.json"   # expiry reminder settings (git-ignored)
EXPIRY_EMAIL_DAYS = 7                          # warn and email at this many days left
EPG_FILE = ROOT / "EPG.xml"
# Extra guide sources per tvg-id (TVPassport, GitHub guides, renamed WebGrab
# channels). See epg_extra.py. These replace WebGrab for the channels listed.
EPG_MAPPINGS_FILE = ROOT / "epg_mappings.json"
# Per-person favourites, copied into a "#FAVS" group at the top. See favorites.py.
FAVORITES_FILE = ROOT / "favorites.json"
# Channel name -> tvg-id for channels the provider leaves blank. See auto_ids.py.
TVG_IDS_FILE = ROOT / "tvg_ids.json"
FAVORITES_REPORT = WORK / "favorites_report.txt"
EPG_MISSING_REPORT = WORK / "epg_missing.txt"   # playlist channels with no listings
STREAM_FORMAT = "ts"               # or "m3u8"
# Strip "ᴴᴰ/ᴿᴬᵂ ⁶⁰ᶠᵖˢ"-style decorations from channel and group names in the
# published playlists. strong.m3u keeps the provider's names because Channel
# Studio builds its edits from it.
CLEAN_NAMES = True
UPPERCASE_NAMES = True             # "CTV Comedy" -> "CTV COMEDY" in the published playlists

# Live filter (same as the old "--no-uk" runs): US + Canada + sports, no UK.
COUNTRIES = ["us", "ca"]
EXCLUDE = [c.strip() for c in X.DEFAULT_EXCLUDE.split(",") if c.strip()] + ["uk"]
KEEP_SPORTS = True

# TV guide sources
WEBGRAB_GUIDES = r"\\ragnar\f\WebGrabFiles\list*\guide.xml"
# Extra XMLTV files merged after WebGrab (they only fill gaps).
EXTRA_GUIDES = []
# The vendor's xmltv.php currently has channel names but no programmes, so
# it adds nothing. Turn on if that changes.
USE_VENDOR_EPG = False
VENDOR_EPG_CACHE = WORK / "EPGStrong.xml"
# True = only keep guide channels used by a playlist (much smaller file).
# False = keep everything (what the old merge did; needed if you map guide
# channels by hand in TiviMate).
TRIM_EPG = False

WEBROOT = r"\\ragnar\f\wwwroot"    # files are copied here after building
SIZE_WARN_MB = 90                  # GitHub rejects files over 100 MB


def log(msg=""):
    print(msg, flush=True)


# ------------------------------------------------------------------ accounts
def load_accounts():
    if not ACCOUNTS_FILE.exists():
        sys.exit(f"Can't find {ACCOUNTS_FILE} (columns: Name,Server,User,Pass)")
    rows = {}
    with open(ACCOUNTS_FILE, encoding="utf-8-sig", newline="") as f:
        for r in csv.DictReader(f):
            name = (r.get("Name") or "").strip()
            if not name or name.startswith("#"):
                continue
            server = (r.get("Server") or "").strip().rstrip("/")
            if server and not server.startswith("http"):
                server = "http://" + server
            rows[name.casefold()] = {
                "name": name, "server": server,
                "user": (r.get("User") or "").strip(), "pw": (r.get("Pass") or "").strip(),
            }
    return rows


def api_retry(base, user, pw, action=None, tries=3, **extra):
    for attempt in range(tries):
        try:
            return X.api(base, user, pw, action, **extra)
        except Exception:
            if attempt == tries - 1:
                raise
            time.sleep(3 * (attempt + 1))


def account_expiry(acct, name):
    """Main's status and expiry: (log text, days left or None, cached info).
    Asks the server at most once a day (saved in work/account_info.json) to keep
    provider requests down. Never fails the build."""
    cached = {}
    try:
        cached = json.loads(ACCOUNT_INFO_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    fresh = (cached.get("account") == name
             and time.time() - cached.get("checked", 0) < ACCOUNT_CHECK_HOURS * 3600)
    if not fresh:
        try:
            info = X.api(acct["server"], acct["user"], acct["pw"])
            ui = info.get("user_info", {}) if isinstance(info, dict) else {}
            if str(ui.get("auth")) != "1":
                return f"{name}: login failed", None, cached
            cached.update({"account": name, "checked": time.time(),
                           "status": ui.get("status"), "exp_date": ui.get("exp_date")})
            ACCOUNT_INFO_FILE.write_text(json.dumps(cached), encoding="utf-8")
        except Exception as e:
            if not cached.get("checked"):
                return f"{name}: couldn't check expiry ({e})", None, cached
    try:
        days = int((int(float(cached.get("exp_date"))) - time.time()) // 86400)
    except (TypeError, ValueError):
        days = None   # unlimited or unknown
    when = time.strftime("%Y-%m-%d %H:%M", time.localtime(cached["checked"]))
    text = (f"{name.upper()} ACCOUNT EXPIRES: {X.format_expiry(cached.get('exp_date'))}"
            f"  [status {cached.get('status')}, checked {when}]")
    return text, days, cached


def expiry_banner(text, days):
    warn = days is not None and days <= EXPIRY_EMAIL_DAYS
    bar = ("!" if warn else "=") * max(60, len(text) + 4)
    lines = [bar, f"  {text}"]
    if warn:
        lines.append("  >>> RENEW THE ACCOUNTS SOON <<<")
    lines.append(bar)
    return "\n".join(lines)


def email_expiry_warning(text, days, cached, log_fn):
    """Email once per renewal period when Main is EXPIRY_EMAIL_DAYS or fewer days
    from expiring. Settings live in config/email.json (git-ignored); no file =
    no email."""
    if days is None or days > EXPIRY_EMAIL_DAYS or not EMAIL_FILE.exists():
        return
    if cached.get("emailed_for") == cached.get("exp_date"):
        return   # already sent for this expiry date
    try:
        cfg = json.loads(EMAIL_FILE.read_text(encoding="utf-8-sig"))
        pw = str(cfg.get("app_password", "")).replace(" ", "")
        if not pw or "PASTE" in pw.upper():
            log_fn("  Expiry reminder email not set up yet (add the app password to config/email.json)")
            return
        cfg["app_password"] = pw
        msg = email.message.EmailMessage()
        msg["Subject"] = f"IPTV account expires in {days} day{'s' if days != 1 else ''}"
        msg["From"] = cfg["from"]
        msg["To"] = cfg.get("to") or cfg["from"]
        msg.set_content(f"{text}\n\nTime to renew the accounts.\n\n- shogun build.py")
        with smtplib.SMTP_SSL(cfg.get("smtp", "smtp.gmail.com"), int(cfg.get("port", 465)),
                              timeout=30) as smtp:
            smtp.login(cfg["from"], cfg["app_password"])
            smtp.send_message(msg)
        cached["emailed_for"] = cached.get("exp_date")
        ACCOUNT_INFO_FILE.write_text(json.dumps(cached), encoding="utf-8")
        log_fn(f"  Sent expiry reminder email to {msg['To']}")
    except Exception as e:
        log_fn(f"  WARNING: couldn't send the expiry reminder email ({e})")


# ------------------------------------------------------------------ playlists
def build_baseline(cats, live):
    """Filter the Main account's channel list. Mirrors Xtream2m3u.main()."""
    entries, removed, game_chans, moves = [], [], [], {}
    game_groups = {g.upper(): label for g, label in X.GAME_EPG_GROUPS.items()}
    for s in live:
        name = X.clean(s.get("name"))
        group = cats.get(str(s.get("category_id")), "Live")
        rule = (X.channel_name_removal_rule(name) or X.exact_removal_rule(name, group)
                or X.exact_removal_rule(X.tidy_name(name), group))
        if rule:
            removed.append((name, group, rule))
            continue
        if (X.hidden_group(group, BASELINE) or X.is_adult(group) or X.is_separator(name)
                or X.foreign_name(name) or X.foreign_name(X.tidy_name(name))
                or X.excluded(group, EXCLUDE)
                or X.is_french_canada(group)):
            continue
        if not (X.country_of(group, COUNTRIES) or (KEEP_SPORTS and X.is_sports(group))):
            continue
        # Same-name channels in a group are kept: often one stream works when the other doesn't.
        tvg_id = s.get("epg_channel_id")
        show = X.tidy_name(name)
        if group.upper() in game_groups:
            tvg_id = f"game.{s['stream_id']}"
            game_chans.append((tvg_id, show, X.channel_logo(s.get("stream_icon")), game_groups[group.upper()]))
        moved_to = X.move_channel_group(show, group)
        if X.hidden_group(moved_to, BASELINE):   # moved into a hidden group (Faith, Shopping)
            removed.append((name, group, f"hidden group {moved_to.upper()}"))
            continue
        if moved_to.upper() != X.tidy_group(group).upper():
            moves[(X.tidy_group(group).upper(), moved_to.upper())] = \
                moves.get((X.tidy_group(group).upper(), moved_to.upper()), 0) + 1
        entries.append({
            "group": group,
            "moved": moved_to,
            "extinf": X.extinf(show, moved_to, X.channel_logo(s.get("stream_icon")), tvg_id),
            "path": f"{s['stream_id']}.{STREAM_FORMAT}",
        })
    for (src, dst), n in sorted(moves.items()):
        log(f"  Moved {n} channel(s): {src} -> {dst}")
    return entries, removed, game_chans


def render(entries, acct, playlist_name):
    q = urllib.parse.quote
    prefix = f"{acct['server']}/live/{q(acct['user'], safe='')}/{q(acct['pw'], safe='')}/"
    lines = []
    for e in entries:
        # Hide by the group the channel ENDS UP in, so picks promoted out of a
        # hidden group (e.g. USA ABC -> USA LOCALS) show in family playlists.
        if playlist_name and X.hidden_group(e["moved"], playlist_name):
            continue
        lines.append(e["extinf"])
        lines.append(prefix + e["path"])
    return lines


def load_edits():
    if not EDITS_FILE.exists():
        log("No edits.json - playlists are left as generated.")
        return None
    config = json.loads(EDITS_FILE.read_text(encoding="utf-8-sig"))
    target = config.get("playlist")
    edits = APC.validate_config(config, Path(target if target and target != "*" else "any.m3u"))
    return config, edits


def apply_edits(lines, edit_bundle, playlist_name):
    """In-memory version of apply_playlist_config.apply_config."""
    if not edit_bundle:
        return 0, 0
    config, edits = edit_bundle
    if config["playlist"] != "*" and config["playlist"].casefold() != playlist_name.casefold():
        return 0, 0
    identities = APC.playlist_identities(lines)
    # Fallback for edits made before a channel changed group (e.g. a new move
    # rule): match on everything except the group, if that's unambiguous.
    loose = {}
    for ident, line_index in identities.items():
        key = (ident[0], ident[1], ident[3], ident[4])
        loose[key] = None if key in loose else line_index
    used = set()
    removals, applied, missing = [], 0, 0
    for entry, (identity, changes, remove) in zip(config["channels"], edits):
        i = identities.get(identity)
        if i is None:
            i = loose.get((identity[0], identity[1], identity[3], identity[4]))
        if i is None or i in used:
            missing += 1
            continue
        used.add(i)
        applied += 1
        if remove:
            removals.append((i, APC.channel_stream_line(lines, i)))
            continue
        line = APC.apply_changes(lines[i], changes)
        lines[i] = APC.set_attribute(line, "channel-studio-id", entry["id"])
    for start, end in sorted(removals, reverse=True):
        del lines[start:end + 1]
    return applied, missing


def clean_display(lines):
    """Last step: strip ᴴᴰ/ᴿᴬᵂ ⁶⁰ᶠᵖˢ-style decorations from channel and group names.
    Runs after edits.json, so Channel Studio edits keep matching the provider names.
    If stripping would give two different channels in a group the same name
    (e.g. "NBA: ATLANTA HAWKS" and "NBA: ATLANTA HAWKS ᴴᴰ"), the tag is kept
    as plain text instead ("NBA: ATLANTA HAWKS HD")."""
    rows = []
    for i, line in enumerate(lines):
        if line.startswith("#EXTINF"):
            meta, title = APC.split_extinf(line)
            attrs = APC.parse_attributes(meta)
            group = X.strip_decorations(attrs.get("group-title", ""))
            rows.append((i, attrs, title, group))
    def key(title):
        name = X.strip_decorations(title)
        return name.upper() if UPPERCASE_NAMES else name

    def final(text, keep):
        name = X.strip_decorations(text, keep)
        return name.upper() if UPPERCASE_NAMES else name

    originals = {}
    for _, attrs, title, group in rows:
        originals.setdefault((group, key(title)), set()).add(title)
    for i, attrs, title, group in rows:
        keep = len(originals[(group, key(title))]) > 1
        line = lines[i]
        if "group-title" in attrs and group != attrs["group-title"]:
            line = APC.set_attribute(line, "group-title", group)
        if "tvg-name" in attrs:
            name = final(attrs["tvg-name"], keep)
            if name != attrs["tvg-name"]:
                line = APC.set_attribute(line, "tvg-name", name)
        meta, _ = APC.split_extinf(line)
        lines[i] = meta + "," + final(title, keep)


def write_text(path, text):
    tmp = Path(str(path) + ".tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    os.replace(tmp, path)


def write_playlist(path, lines):
    write_text(path, "#EXTM3U\n" + "\n".join(lines) + "\n")


TVG_ID_RE = re.compile(r'tvg-id="([^"]*)"')


# ------------------------------------------------------------------ TV guide
CHAN_RE = re.compile(rb"<channel\b[^>]*?(?:/>|>.*?</channel\s*>)", re.S)
PROG_RE = re.compile(rb"<programme\b[^>]*?(?:/>|>.*?</programme\s*>)", re.S)
ID_RE = re.compile(rb"""\bid\s*=\s*(["'])(.*?)\1""", re.S)
CHANNEL_ATTR_RE = re.compile(rb"""\bchannel\s*=\s*(["'])(.*?)\1""", re.S)
START_RE = re.compile(rb"""\bstart\s*=\s*(["'])(.*?)\1""")
STOP_RE = re.compile(rb"""\bstop\s*=\s*(["'])(.*?)\1""")
TV_RE = re.compile(rb"<tv\b([^>]*)>")


def _attr(regex, head):
    m = regex.search(head)
    return m.group(2).strip() if m else b""


def _times_ok(start, stop):
    if len(start) < 14 or not start[:14].isdigit():
        return False
    if not stop:
        return True
    if len(stop) >= 14 and stop[:14].isdigit() and start[14:].strip() == stop[14:].strip():
        return stop[:14] > start[:14]            # same time zone: plain compare
    a, b = X.xmltv_time(start.decode()), X.xmltv_time(stop.decode())
    return bool(a and b and b > a)


class Guide:
    def __init__(self):
        self.channels = {}      # low id -> (raw id, xml bytes)
        self.programmes = []    # (low id, raw channel attr, xml bytes)
        self.prog_keys = set()
        self.tv_attrs = b' generator-info-name="build.py"'
        self.dupes = []         # (type, channel, start, source) for --epg-report

    def add(self, data, source, skip_ids=frozenset()):
        """Add one XMLTV document. Returns the set of channel ids it declared."""
        declared = set()
        added_c = added_p = 0
        for m in CHAN_RE.finditer(data):
            block = m.group(0)
            raw = _attr(ID_RE, block[:block.find(b">") + 1])
            low = raw.lower()
            if not raw or low in skip_ids:
                continue
            declared.add(low)
            if low in self.channels:
                self.dupes.append(("Channel", raw, b"", source))
                continue
            self.channels[low] = (raw, block)
            added_c += 1
        for m in PROG_RE.finditer(data):
            block = m.group(0)
            head = block[:block.find(b">") + 1]
            raw = _attr(CHANNEL_ATTR_RE, head)
            low = raw.lower()
            if not raw or low in skip_ids:
                continue
            start, stop = _attr(START_RE, head), _attr(STOP_RE, head)
            if not _times_ok(start, stop):
                continue
            key = (low, start[:14])
            if key in self.prog_keys:
                self.dupes.append(("Programme", raw, start, source))
                continue
            self.prog_keys.add(key)
            self.programmes.append((low, raw, block))
            added_p += 1
        return declared, added_c, added_p

    def write(self, path, keep_ids=None):
        used = {low for low, _, _ in self.programmes if low in self.channels}
        if keep_ids is not None:
            used &= keep_ids
        tmp = Path(str(path) + ".tmp")
        progs = 0
        with open(tmp, "wb") as out:
            out.write(b'<?xml version="1.0" encoding="UTF-8"?>\n<tv' + self.tv_attrs + b">\n")
            for low, (raw, block) in self.channels.items():
                if low in used:
                    out.write(block.strip() + b"\n")
            for low, raw_chan, block in self.programmes:
                if low not in used:
                    continue
                declared = self.channels[low][0]
                if raw_chan != declared:   # make the case match the channel exactly
                    block = CHANNEL_ATTR_RE.sub(
                        lambda m: b'channel="' + declared + b'"', block, count=1)
                out.write(block.strip() + b"\n")
                progs += 1
            out.write(b"</tv>\n")
        os.replace(tmp, path)
        exact = {low.decode("utf-8", "replace"): self.channels[low][0].decode("utf-8", "replace")
                 for low in used}
        return len(used), progs, exact


def read_xml_bytes(path):
    with open(path, "rb") as f:
        data = f.read()
    if data[:2] == b"\x1f\x8b":
        data = gzip.decompress(data)
    return data


def download_vendor_epg(acct):
    """Save xmltv.php to VENDOR_EPG_CACHE. Falls back to the last good copy."""
    params = urllib.parse.urlencode({"username": acct["user"], "password": acct["pw"]})
    url = f"{acct['server']}/xmltv.php?{params}"
    for attempt, wait in enumerate((0, 20, 60)):
        time.sleep(wait)
        try:
            req = urllib.request.Request(url, headers={"User-Agent": X.UA})
            with urllib.request.urlopen(req, timeout=180) as r:
                data = r.read()
            if data[:2] == b"\x1f\x8b":
                data = gzip.decompress(data)
            tmp = Path(str(VENDOR_EPG_CACHE) + ".tmp")
            tmp.write_bytes(data)
            os.replace(tmp, VENDOR_EPG_CACHE)
            return data, "downloaded"
        except Exception as e:
            last = e
    if VENDOR_EPG_CACHE.exists():
        return read_xml_bytes(VENDOR_EPG_CACHE), f"download failed ({last}); using last saved copy"
    return None, f"download failed ({last})"


def guide_files():
    def num(p):
        m = re.search(r"list(\d+)", p, re.I)
        return int(m.group(1)) if m else 10**9
    files = sorted(glob.glob(WEBGRAB_GUIDES), key=num)
    files += [p for p in EXTRA_GUIDES if os.path.exists(p)]
    return files


def build_epg(game_chans, vendor_future, keep_ids, report, playlist_ids=None):
    t0 = time.time()
    g = Guide()
    files = guide_files()
    if not files:
        log(f"  No WebGrab guides found at {WEBGRAB_GUIDES}")
    # Read files in parallel (network share), parse in order so list1 wins over list2.
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        blobs = [(p, d) for p, d in pool.map(lambda p: (p, _safe_read(p)), files) if d is not None]

    # Extra listings first: a channel listed there replaces WebGrab's.
    extra_ids = set()
    if playlist_ids:
        try:
            extra = epg_extra.build_supplement(playlist_ids, EPG_MAPPINGS_FILE,
                                               [d for _, d in blobs], WORK / "github_epg", log)
        except Exception as e:
            extra = None
            log(f"  Extra listings failed ({e}); using WebGrab only")
        if extra:
            (WORK / "epg_extra.xml").write_bytes(extra)
            extra_ids, c, p = g.add(extra, "epg_extra")

    webgrab_ids = set()
    for path, data in blobs:
        ids, c, p = g.add(data, os.path.basename(os.path.dirname(path)) or path,
                          skip_ids=extra_ids)
        webgrab_ids |= ids
    log(f"  WebGrab: {len(files)} files, {len(webgrab_ids)} channels ({time.time() - t0:.1f}s)")

    chans, progs = X.game_epg_xml(game_chans)
    g.add(b"".join(chans + progs), "generated")
    log(f"  Generated event listings: {len(game_chans)} channels")

    if vendor_future is not None:
        data, how = vendor_future.result()
        log(f"  Vendor guide: {how}")
        if data:
            m = TV_RE.search(data)
            if m and m.group(1).strip():
                g.tv_attrs = m.group(1)
            _, c, p = g.add(data, "vendor", skip_ids=webgrab_ids)
            log(f"  Vendor guide added {c} channels, {p} programmes")

    chans_out, progs_out, exact_ids = g.write(EPG_FILE, keep_ids)
    log(f"Saved EPG.xml ({chans_out} channels, {progs_out} programmes, "
        f"{EPG_FILE.stat().st_size / 1048576:.1f} MB) in {time.time() - t0:.1f}s")
    if keep_ids:
        missing = keep_ids - {low for low, _, _ in g.programmes}
        log(f"  Playlist guide IDs with no listings: {len(missing)}")
    if report:
        path = WORK / "WebGrabDuplicates.csv"
        with open(path, "w", encoding="utf-8", newline="") as f:
            w = csv.writer(f)
            w.writerow(("Type", "ChannelId", "Start", "Source"))
            for t, c, s, src in g.dupes:
                w.writerow((t, c.decode(errors="replace"), s.decode(errors="replace"), src))
        log(f"  Wrote {len(g.dupes)} duplicates to {path.name}")
    return exact_ids


def _safe_read(path):
    try:
        return read_xml_bytes(path)
    except OSError as e:
        log(f"  Skipping {path}: {e}")
        return None


# ------------------------------------------------------------------ main
def main():
    ap = argparse.ArgumentParser(description="Build all playlists and EPG.xml")
    ap.add_argument("--no-publish", action="store_true", help="Don't copy files to the web root")
    ap.add_argument("--no-epg", action="store_true", help="Skip the TV guide")
    ap.add_argument("--epg-report", action="store_true", help="Write WebGrabDuplicates.csv")
    a = ap.parse_args()
    t0 = time.time()
    os.chdir(ROOT)
    WORK.mkdir(exist_ok=True)

    accounts = load_accounts()
    main_acct = accounts.get(MAIN_ACCOUNT.casefold())
    if not main_acct:
        sys.exit(f"accounts.csv needs a '{MAIN_ACCOUNT}' row.")
    vpn_main_acct = accounts.get("mainv")

    # Every account sees the same channel list (same stream ids, only the server
    # and login differ), so download it once from Main and render every playlist
    # from it. Mainv is only contacted if Main fails.
    pool = concurrent.futures.ThreadPoolExecutor(8)
    source_acct, entries, removed, game_chans = None, None, [], []
    for name, acct in ((MAIN_ACCOUNT, main_acct), ("Mainv", vpn_main_acct)):
        if not acct:
            continue
        cats_f = pool.submit(X.cat_map, acct["server"], acct["user"], acct["pw"],
                             "get_live_categories")
        live_f = pool.submit(api_retry, acct["server"], acct["user"], acct["pw"],
                             "get_live_streams")
        try:
            cats, live = cats_f.result(), live_f.result() or []
        except Exception as e:
            log(f"{name}: couldn't download the channel list ({e})")
            continue
        if cats and live:
            entries, removed, game_chans = build_baseline(cats, live)
            source_acct = acct
            log(f"Channel list from {name}: kept {len(entries)} of {len(live)} live channels "
                f"({time.time() - t0:.1f}s)")
            break
        log(f"{name}: server returned no live categories/channels")
    if entries is None:
        sys.exit("Couldn't get the channel list from Main or Mainv - nothing built.")
    exp_text, exp_days, exp_info = account_expiry(
        source_acct, MAIN_ACCOUNT if source_acct is main_acct else "Mainv")
    log(expiry_banner(exp_text, exp_days))
    email_expiry_warning(exp_text, exp_days, exp_info, log)

    vendor = (pool.submit(download_vendor_epg, source_acct)
              if (USE_VENDOR_EPG and not a.no_epg) else None)

    if BASELINE:
        write_playlist(ROOT / BASELINE, render(entries, main_acct, None))
        log(f"Saved {BASELINE} (unedited baseline)")
    if VPN_BASELINE and vpn_main_acct:
        write_playlist(ROOT / VPN_BASELINE, render(entries, vpn_main_acct, None))
        log(f"Saved {VPN_BASELINE} (unedited VPN baseline)")

    X.write_removed_channels_report(str(REMOVED_REPORT), "all playlists", removed, reset=True)

    edit_bundle = load_edits()
    favs = FAV.load_favorites(FAVORITES_FILE)
    tvg_table = auto_ids.load(TVG_IDS_FILE)
    fav_report = []
    written, skipped, keep_ids, built = [], [], set(), {}
    playlist_ids, playlist_names = {}, {}   # lower tvg-id -> exact spelling / channel name
    all_playlists = {**PLAYLISTS, **VPN_PLAYLISTS}
    for playlist, acct_name in all_playlists.items():
        key = acct_name.casefold()
        if key not in accounts:
            skipped.append(f"{playlist}: no '{acct_name}' row in accounts.csv")
            continue
        lines = render(entries, accounts[key], playlist)
        applied, missing = apply_edits(lines, edit_bundle, playlist)
        auto_filled = auto_ids.apply(lines, tvg_table)
        if playlist.casefold() in X.AGGRESSIVE_FILTER_PLAYLISTS:
            APC.apply_playlist_rules(lines, playlist)   # re-check after edits move groups
        if CLEAN_NAMES:
            clean_display(lines)
        renamed = local_names.rename(lines, UPPERCASE_NAMES)   # "CW 21 Shreveport KPXJ" style
        renamed += local_names.rename_canada(lines)
        renamed += local_names.strip_quality_tail(lines)
        person = FAV.person_for(playlist, favs)
        if person:
            lines, rep = FAV.add_favorites(lines, favs[person])
            fav_report.append(FAV.format_report(playlist, rep))
            found = sum(1 for _, title, _ in rep if title)
            log(f"  {playlist}: {found} of {len(rep)} favourites found")
        built[playlist] = lines
        keep_ids |= {i.lower() for i in TVG_ID_RE.findall("\n".join(lines[0::2])) if i}
        for info in lines[0::2]:
            m = TVG_ID_RE.search(info)
            if m and m.group(1):
                playlist_ids.setdefault(m.group(1).lower(), m.group(1))
                playlist_names.setdefault(m.group(1).lower(), info.rsplit(",", 1)[-1].strip())
        log(f"Built {playlist} ({len(lines) // 2} channels, {acct_name}; "
            f"{applied} edits applied" + (f", {missing} not matched" if missing else "")
            + (f", {auto_filled} tvg-ids filled by name" if auto_filled else "")
            + (f", {renamed} local stations renamed" if renamed else "") + ")")

    if FAVS_PLAYLIST and FAVS_SOURCE in built:
        src = built[FAVS_SOURCE]
        built[FAVS_PLAYLIST] = [x for i in range(0, len(src) - 1, 2)
                                if f'group-title="{FAV.GROUP}"' in src[i]
                                for x in src[i:i + 2]]
        log(f"Built {FAVS_PLAYLIST} ({len(built[FAVS_PLAYLIST]) // 2} channels, "
            f"the #FAVS of {FAVS_SOURCE})")

    if fav_report:
        write_text(FAVORITES_REPORT, "\n".join(fav_report))

    exact_ids = {}
    if not a.no_epg:
        log("Building EPG.xml...")
        exact_ids = build_epg(game_chans, vendor,
                              {i.encode() for i in keep_ids} if TRIM_EPG else None, a.epg_report,
                              playlist_ids)
        missing = sorted(i for i in keep_ids if i not in exact_ids)
        EPG_MISSING_REPORT.write_text(
            "Playlist tvg-ids with no guide listings. Map them in epg_mappings.json.\n\n"
            + "".join(f"{playlist_ids[i]}\t{playlist_names.get(i, '')}\n" for i in missing),
            encoding="utf-8")
        log(f"  {len(keep_ids) - len(missing)} of {len(keep_ids)} playlist tvg-ids have listings; "
            f"the rest are in {EPG_MISSING_REPORT.relative_to(ROOT)}")

    # Copy the guide's exact spelling of each tvg-id into the playlists
    # ("AMC.ca" -> "amc.ca"), so players that match case-sensitively find it.
    fixed = 0
    for playlist, lines in built.items():
        for i in range(0, len(lines), 2):
            m = TVG_ID_RE.search(lines[i])
            exact = exact_ids.get(m.group(1).lower()) if m and m.group(1) else None
            if exact and exact != m.group(1):
                lines[i] = lines[i][:m.start(1)] + exact + lines[i][m.end(1):]
                fixed += 1
        write_playlist(ROOT / playlist, lines)
        written.append(playlist)
    if fixed:
        log(f"Matched the guide's upper/lower case for {fixed} tvg-ids across all playlists")
    log(f"Saved {', '.join(written)}")
    pool.shutdown(wait=False)

    outputs = [ROOT / p for p in written]
    if BASELINE:
        outputs.append(ROOT / BASELINE)
    if VPN_BASELINE:
        outputs.append(ROOT / VPN_BASELINE)
    if not a.no_epg:
        outputs.append(EPG_FILE)
    for path in outputs:
        mb = path.stat().st_size / 1048576
        if mb > SIZE_WARN_MB:
            log(f"WARNING: {path.name} is {mb:.1f} MB - GitHub rejects files over 100 MB")

    if not a.no_publish:
        if os.path.isdir(WEBROOT):
            for path in outputs:
                shutil.copy2(path, os.path.join(WEBROOT, path.name))
            log(f"Copied {len(outputs)} files to {WEBROOT}")
        else:
            log(f"WARNING: web root {WEBROOT} not reachable - files not copied there")

    for s in skipped:
        log(f"SKIPPED {s} (old file left as it was)")
    log(expiry_banner(exp_text, exp_days))
    log(f"Done in {time.time() - t0:.1f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
