"""
epg_extra.py - extra guide listings for channels WebGrab doesn't cover.

build.py calls build_supplement() while building EPG.xml. The result is
merged BEFORE the WebGrab guides, so a channel listed here replaces
WebGrab's listings for it. If a source returns nothing for a channel, that
channel is left out and WebGrab's listings (if any) are used instead.

Mappings live in epg_mappings.json in the repo root: playlist tvg-id -> source.

    "https://www.tvpassport.com/tv-listings/stations/amc-canada/3822"
        scrape that TVPassport station page (EPG_DAYS days)
    "externalepg" or "externalepg:<id>"
        the ferteque/Curated-M3U-Repository guides on GitHub, under the
        same id or under <id>
    "provider:<id>"
        WebGrab's listings for channel <id>, published under this tvg-id

Only uses the Python standard library.
"""
import copy
import gzip
import http.cookiejar
import io
import json
import os
import re
import shutil
import ssl
import sys
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path

EPG_DAYS = 4
TVPASSPORT_TZ = "America/New_York"   # the timezone TVPassport is told to show
SAVE_TZ_URL = "https://www.tvpassport.com/my-passport/dashboard/save_timezone"
GITHUB_EPGS = {
    "epg14": "https://github.com/ferteque/Curated-M3U-Repository/raw/refs/heads/main/epg14.xml.gz",
    "epg6": "https://github.com/ferteque/Curated-M3U-Repository/raw/refs/heads/main/epg6.xml.gz",
}
UA = "Mozilla/5.0"
# Keep EPG.xml small (GitHub rejects files over 100 MB): only these programme
# details are copied from the GitHub guides, and finished programmes are dropped.
KEEP_TAGS = {"title", "sub-title", "desc", "category", "episode-num", "new", "live",
             "previously-shown", "date"}


def _noop(msg):
    pass


# ------------------------------------------------------------------ mappings
def load_mappings(path):
    """{lower tvg-id: (kind, target)} for every non-blank entry."""
    path = Path(path)
    if not path.exists():
        return {}
    with path.open("r", encoding="utf-8") as f:
        raw = json.load(f)
    result = {}
    for tvg_id, value in raw.items():
        value = (value or "").strip() if isinstance(value, str) else ""
        lower = value.lower()
        if not value:
            continue
        if lower.startswith(("http://", "https://")):
            result[tvg_id.lower()] = ("tvpassport", value)
        elif lower == "externalepg":
            result[tvg_id.lower()] = ("github", tvg_id)
        elif lower.startswith("externalepg:"):
            result[tvg_id.lower()] = ("github", value.split(":", 1)[1].strip() or tvg_id)
        elif lower.startswith("provider:"):
            result[tvg_id.lower()] = ("provider", value.split(":", 1)[1].strip() or tvg_id)
    return result


# ------------------------------------------------------------------ XMLTV
def _xmltv_time(value):
    value = value.strip()
    if " " not in value:
        value = value[:14] + " +0000"
    return datetime.strptime(value, "%Y%m%d%H%M%S %z")


def read_xmltv(source, wanted, trim=False):
    """Stream XMLTV (path or bytes) and keep only the wanted channels.

    wanted: {lower source channel id: [output ids]}.
    Returns ({out id: <channel>}, {out id: [<programme>, ...]}).
    trim=True drops finished programmes and details not in KEEP_TAGS.
    """
    now = datetime.now(timezone.utc)
    channels, programmes, seen = {}, {}, set()
    if isinstance(source, (bytes, bytearray)):
        f = io.BytesIO(gzip.decompress(source) if source[:2] == b"\x1f\x8b" else source)
    else:
        with open(source, "rb") as fh:
            magic = fh.read(2)
        f = gzip.open(source, "rb") if magic == b"\x1f\x8b" else open(source, "rb")
    with f:
        root = None
        for event, elem in ET.iterparse(f, events=("start", "end")):
            if root is None:
                root = elem
                continue
            if event != "end" or elem.tag not in ("channel", "programme"):
                continue
            attr = "id" if elem.tag == "channel" else "channel"
            out_ids = wanted.get((elem.get(attr) or "").lower(), [])
            if elem.tag == "channel":
                for out in out_ids:
                    if out not in channels:
                        ch = copy.deepcopy(elem)
                        ch.set("id", out)
                        channels[out] = ch
            elif out_ids:
                start, stop = elem.get("start"), elem.get("stop")
                title = (elem.findtext("title") or "").strip()
                try:
                    good = bool(start and title) and (not stop or _xmltv_time(stop) > _xmltv_time(start))
                except ValueError:
                    good = False
                if good and trim and _xmltv_time(stop or start) < now:
                    good = False
                if good:
                    if trim:
                        for child in list(elem):
                            if child.tag not in KEEP_TAGS:
                                elem.remove(child)
                    for out in out_ids:
                        key = (out, start[:14])
                        if key not in seen:
                            seen.add(key)
                            prog = copy.deepcopy(elem)
                            prog.set("channel", out)
                            programmes.setdefault(out, []).append(prog)
            root.clear()
    return channels, programmes


def _reverse(pairs):
    wanted = {}
    for out_id, source_id in pairs:
        wanted.setdefault(source_id.lower(), []).append(out_id)
    return wanted


# ------------------------------------------------------------------ TVPassport
class _ListingParser(HTMLParser):
    """Collects the data-* attributes of every <div class="list-group-item">."""

    def __init__(self):
        super().__init__()
        self.items = []

    def handle_starttag(self, tag, attrs):
        if tag != "div":
            return
        a = dict(attrs)
        if "list-group-item" in (a.get("class") or "").split():
            self.items.append(a)


def tvpassport_session():
    """Opener whose cookie tells TVPassport to show Eastern times (VPN-proof)."""
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
    opener.addheaders = [("User-Agent", UA)]
    data = urllib.parse.urlencode({"timezone": TVPASSPORT_TZ}).encode()
    with opener.open(SAVE_TZ_URL, data=data, timeout=15) as r:
        r.read()
    return opener


def _eastern_to_utc(local):
    """US Eastern wall time -> UTC. Done by hand because Windows Python has
    no timezone database without the tzdata package."""
    def nth_sunday(year, month, n):
        d = datetime(year, month, 1)
        return d + timedelta(days=(6 - d.weekday()) % 7 + 7 * (n - 1))
    dst_start = nth_sunday(local.year, 3, 2).replace(hour=2)
    dst_end = nth_sunday(local.year, 11, 1).replace(hour=2)
    offset = 4 if dst_start <= local < dst_end else 5
    return (local + timedelta(hours=offset)).replace(tzinfo=timezone.utc)


def tvpassport_programmes(opener, base_url, days=EPG_DAYS, log=_noop):
    today = datetime.now(timezone.utc) - timedelta(hours=5)   # Eastern date, near enough
    progs, seen = [], set()
    for i in range(days):
        date = (today + timedelta(days=i)).strftime("%Y-%m-%d")
        try:
            with opener.open(f"{base_url.rstrip('/')}/{date}", timeout=15) as r:
                html = r.read().decode("utf-8", "replace")
        except Exception as e:
            log(f"    {date}: {e}")
            continue
        p = _ListingParser()
        p.feed(html)
        for a in p.items:
            st = a.get("data-st")
            title = (a.get("data-episodetitle") or a.get("data-showname") or a.get("data-showtitle")
                     or a.get("data-seriesname") or a.get("data-showtype"))
            if not st or not title:
                continue
            start = _eastern_to_utc(datetime.strptime(st, "%Y-%m-%d %H:%M:%S"))
            stop = start + timedelta(minutes=int(a.get("data-duration") or 30))
            key = (start, title)
            if key in seen:
                continue
            seen.add(key)
            progs.append({"start": start.strftime("%Y%m%d%H%M%S +0000"),
                          "stop": stop.strftime("%Y%m%d%H%M%S +0000"),
                          "title": title, "desc": a.get("data-description") or ""})
    return sorted(progs, key=lambda p: p["start"])


# ------------------------------------------------------------------ TLS
def _der_not_after(der):
    """notAfter of a DER X.509 certificate as a UTC datetime (None if unreadable)."""
    def tlv(buf, i):
        tag, n = buf[i], buf[i + 1]
        i += 2
        if n & 0x80:
            k = n & 0x7F
            n = int.from_bytes(buf[i:i + k], "big")
            i += k
        return tag, i, i + n            # tag, content start, content end
    try:
        _, i, _ = tlv(der, 0)           # Certificate
        _, i, _ = tlv(der, i)           # TBSCertificate
        if der[i] == 0xA0:              # [0] version
            i = tlv(der, i)[2]
        for _ in range(3):              # serial, signature, issuer
            i = tlv(der, i)[2]
        _, i, _ = tlv(der, i)           # validity
        i = tlv(der, i)[2]              # skip notBefore
        tag, a, b = tlv(der, i)
        text = der[a:b].decode("ascii").rstrip("Z")
        fmt = "%y%m%d%H%M%S" if tag == 0x17 else "%Y%m%d%H%M%S"
        return datetime.strptime(text, fmt).replace(tzinfo=timezone.utc)
    except (IndexError, ValueError, UnicodeDecodeError):
        return None


_SSL_CONTEXT = None


def ssl_context():
    """Certificate-checking TLS context. On Windows it loads the system roots
    itself and skips EXPIRED ones: Windows can keep an old expired copy of a
    root (ISRG Root X2, Sep 2025) that Python then builds GitHub's chain through
    and rejects with "certificate has expired"."""
    global _SSL_CONTEXT
    if _SSL_CONTEXT is None:
        if sys.platform != "win32":
            _SSL_CONTEXT = ssl.create_default_context()
        else:
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)   # verifies certs + host name
            now = datetime.now(timezone.utc)
            for store in ("ROOT", "CA"):
                try:
                    certs = ssl.enum_certificates(store)
                except OSError:
                    continue
                for der, enc, trust in certs:
                    if enc != "x509_asn":
                        continue
                    if trust is not True and "1.3.6.1.5.5.7.3.1" not in trust:
                        continue        # not trusted for server authentication
                    end = _der_not_after(der)
                    if end is not None and end < now:
                        continue        # expired copy
                    try:
                        ctx.load_verify_locations(cadata=der)
                    except ssl.SSLError:
                        pass
            _SSL_CONTEXT = ctx
    return _SSL_CONTEXT


# ------------------------------------------------------------------ GitHub guides
def github_guides(cache_dir, log=_noop):
    """Download each GitHub guide when it changed. Returns usable .gz paths."""
    cache_dir = Path(cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    meta_file = cache_dir / "meta.json"
    try:
        meta = json.loads(meta_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        meta = {}
    paths = []
    for key, url in GITHUB_EPGS.items():
        gz = cache_dir / f"{key}.xml.gz"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA}, method="HEAD")
            with urllib.request.urlopen(req, timeout=60, context=ssl_context()) as r:
                etag = r.headers.get("ETag") or r.headers.get("Content-Length")
            if gz.exists() and etag and meta.get(key) == etag:
                paths.append(gz)
                continue
            log(f"    downloading {key}.xml.gz")
            tmp = gz.with_name(gz.name + ".tmp")
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=180, context=ssl_context()) as r, open(tmp, "wb") as out:
                shutil.copyfileobj(r, out)
            os.replace(tmp, gz)
            meta[key] = etag
            meta_file.write_text(json.dumps(meta, indent=2), encoding="utf-8")
        except Exception as e:
            log(f"    {key}: {e}" + ("; using cached copy" if gz.exists() else "; skipped"))
            if not gz.exists():
                continue
        paths.append(gz)
    return paths


# ------------------------------------------------------------------ main entry
def build_supplement(playlist_ids, mappings_file, webgrab_blobs, cache_dir, log=_noop):
    """Build the extra listings for mapped playlist channels.

    playlist_ids: {lower tvg-id: exact tvg-id as the playlists spell it}
    webgrab_blobs: list of XMLTV bytes (for provider:<id> mappings)
    Returns XMLTV bytes, or None when nothing was mapped or found.
    """
    mappings = load_mappings(mappings_file)
    active = {low: m for low, m in mappings.items() if low in playlist_ids}
    if not active:
        return None
    out_channels, out_progs, counts = {}, {}, {"tvpassport": 0, "github": 0, "provider": 0}

    # provider:<id> -> WebGrab channel under another id
    wanted = _reverse((playlist_ids[low], t) for low, (k, t) in active.items() if k == "provider")
    if wanted:
        for blob in webgrab_blobs:
            chans, progs = read_xmltv(blob, wanted)
            for cid, progs_ in progs.items():
                if cid not in out_progs:
                    out_progs[cid] = progs_
                    out_channels[cid] = chans.get(cid)
                    counts["provider"] += 1

    # externalepg -> GitHub guides
    wanted = _reverse((playlist_ids[low], t) for low, (k, t) in active.items() if k == "github")
    if wanted:
        for path in github_guides(cache_dir, log):
            try:
                chans, progs = read_xmltv(path, wanted, trim=True)
            except Exception as e:
                log(f"    could not read {path.name}: {e}")
                continue
            for cid, progs_ in progs.items():
                if cid not in out_progs:
                    out_progs[cid] = progs_
                    out_channels[cid] = chans.get(cid)
                    counts["github"] += 1

    # TVPassport
    tvp = [(playlist_ids[low], t) for low, (k, t) in active.items() if k == "tvpassport"]
    if tvp:
        try:
            opener = tvpassport_session()
        except Exception as e:
            log(f"    TVPassport unavailable: {e}")
            opener = None
        cache = {}
        for cid, url in tvp if opener else []:
            if url not in cache:
                cache[url] = tvpassport_programmes(opener, url, log=log)
            if not cache[url]:
                log(f"    TVPassport: nothing for {cid}")
                continue
            progs = []
            for p in cache[url]:
                el = ET.Element("programme", start=p["start"], stop=p["stop"], channel=cid)
                ET.SubElement(el, "title").text = p["title"]
                if p["desc"]:
                    ET.SubElement(el, "desc").text = p["desc"]
                progs.append(el)
            out_progs[cid] = progs
            out_channels[cid] = None
            counts["tvpassport"] += 1

    log("  Extra listings: " + ", ".join(f"{k} {v}" for k, v in counts.items())
        + f" (of {len(active)} mapped playlist channels)")
    if not out_progs:
        return None

    tv = ET.Element("tv")
    for cid in out_progs:
        ch = out_channels.get(cid)
        if ch is None:
            ch = ET.Element("channel", id=cid)
            ET.SubElement(ch, "display-name").text = cid
        tv.append(ch)
    for progs in out_progs.values():
        tv.extend(progs)
    return ET.tostring(tv, encoding="utf-8", xml_declaration=True)
