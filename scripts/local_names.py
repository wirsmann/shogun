"""
local_names.py - give US local network stations one name format:

    "CW 54 [BALTIMORE]"              -> "CW 54 Baltimore WNUV"
    "SEATTLE WA KING NBC 5 (A)"      -> "NBC 5 Seattle KING"
    "NBC 3 (KSNV) LAS VEGAS (H)"     -> "NBC 3 Las Vegas KSNV"

i.e. network, channel number, city, call sign. A part that can't be found is
left out. Runs in build.py after clean_display (so after edits.json and the
automatic tvg-ids, which match on the provider names) and before favorites.

Only the USA LOCALS / USA ABC / CBS / NBC / FOX / CW groups are touched, and
only names that look like a local station: news, sports and cable channels
("NBC SPORTS BOSTON", "FOX NEWS") are left alone.

Only uses the Python standard library.
"""
import re
from collections import Counter

import apply_playlist_config as APC

GROUPS = {"USA LOCALS", "USA ABC", "USA CBS", "USA NBC", "USA FOX", "USA CW"}
NETWORKS = ("ABC", "CBS", "NBC", "FOX", "CW", "MY")
NETWORK_ALIASES = {"MYTV": "MY"}
# A name with any of these words is a news/sports/cable channel, not a station.
SKIP_WORDS = {"NEWS", "SPORTS", "SPORT", "GOLF", "WEATHER", "BUSINESS", "DEPORTES",
              "SOCCER", "CNBC", "BRAVO", "E!", "SYFY", "UNIVERSO", "NETWORK", "LX",
              "NECN", "MORNING", "CBSN", "GOLD", "FOREVER", "INTERNATIONAL"}
FEED_TAGS = {"A", "D", "H", "F", "S", "P", "PC", "SP", "EAST"}
STATES = set("""AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO
MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY DC""".split())
STATE_NAMES = {"ALABAMA", "CALIFORNIA", "MAINE", "NEW MEXICO", "FLORIDA", "TEXAS", "GEORGIA"}
# Provider typos and odd spellings.
CITY_FIXES = {
    "DERVER": "DENVER", "CORPCHRISTI": "CORPUS CHRISTI", "DISCTRICT OF COLUMBIA": "WASHINGTON",
    "APLENA": "ALPENA", "ATIN": "AUSTIN", "BINGHAMPTON": "BINGHAMTON", "CHARLES": "LAKE CHARLES",
}
# Whole names that need a hand-made answer.
NAME_FIXES = {
    "CW PIX 11": "CW 11 New York WPIX",
    "CBS 4 (#) BUFFALO": "CBS 4 Buffalo WIVB",
    "SBC FRESNO (KGPE)": "CBS Fresno KGPE",
}
CALL_RE = re.compile(r"^([WK][A-Z]{2,3})(?:-?(?:TV|LD|DT\d?|CD\d?|\d))?$")
NUMBER_RE = re.compile(r"^\d{1,2}(?:/\d{1,2})?$")
ID_CALL_RE = re.compile(
    r"^(?:(abc|cbs|nbc|fox|cw|my)\d+)?([wk][a-z]{3})(?:dt\d?|ld\d?|cd\d?)?[a-z]*\.us$|"
    r"^([wk][a-z]{2,3})(?:dt\d?|ld\d?|cd\d?)?\.us$")


def _title_case(text):
    words = []
    for w in text.split():
        words.append("/".join("-".join(q[:1].upper() + q[1:].lower() for q in p.split("-"))
                              for p in w.split("/")))
    return " ".join(words)


def call_from_id(tvg_id, network):
    m = ID_CALL_RE.match((tvg_id or "").lower())
    if not m:
        return ""
    if m.group(2):
        if m.group(1) and m.group(1).upper() != network:
            return ""
        return m.group(2).upper()
    return m.group(3).upper()


def parse(title, tvg_id=""):
    """Returns (network, number, city, call) or None if it isn't a local station."""
    upper = " ".join(title.upper().split())
    if upper in NAME_FIXES:
        return None
    words = set(re.findall(r"[A-Z0-9!]+", upper.replace("NEWPORT NEWS", "NEWPORTNEWS")))
    if words & SKIP_WORDS or "MS NOW" in upper:
        return None
    # bracketed or parenthesised parts
    city_parts, call = [], ""
    def paren(m):
        nonlocal call
        inner = m.group(1).strip()
        first = inner.split("/")[0].strip()
        cm = CALL_RE.match(first.replace(" ", ""))
        if cm and not call:
            call = cm.group(1)
        elif inner in FEED_TAGS or inner in STATES or inner == "#":
            pass
        else:
            city_parts.append(inner)
        return " "
    rest = re.sub(r"\(([^)]*)\)", paren, upper)
    rest = re.sub(r"\[([^\]]*)\]", lambda m: (city_parts.append(m.group(1)), " ")[1], rest)
    tokens = [t for t in rest.split() if t not in ("-", "/")]
    tokens = [NETWORK_ALIASES.get(t, t) for t in tokens]
    net_idx = next((i for i, t in enumerate(tokens) if t in NETWORKS), None)
    if net_idx is None:
        return None
    network = tokens[net_idx]
    number = ""
    used = {net_idx}
    if net_idx + 1 < len(tokens) and NUMBER_RE.match(tokens[net_idx + 1]):
        number = tokens[net_idx + 1]
        used.add(net_idx + 1)
        if net_idx + 2 < len(tokens) and tokens[net_idx + 2] in ("PLUS", "XTRA"):
            number += " " + tokens[net_idx + 2].title()
            used.add(net_idx + 2)
    # bare call sign: right after the network/number, or right after a state code
    for i, t in enumerate(tokens):
        if i in used or call:
            continue
        prev = tokens[i - 1] if i else ""
        after_net = (i - 1) in used and (i - 1) >= net_idx
        if CALL_RE.match(t) and (after_net or prev in STATES):
            call = CALL_RE.match(t).group(1)
            used.add(i)
    leftover = [t for i, t in enumerate(tokens)
                if i not in used and t not in STATES and t not in ("NET", "AREA", "TV")]
    if city_parts:
        city = " ".join(city_parts)
    else:
        city = " ".join(leftover)
    city = " ".join(w for w in city.split() if w not in STATES)
    for name in STATE_NAMES:
        if city == name:
            city = ""
        elif city.endswith(" " + name):
            city = city[: -len(name) - 1]
    city = CITY_FIXES.get(city.strip(), city.strip())
    if not call:
        call = call_from_id(tvg_id, network)
    if not (call or city):
        return None
    return network, number, city, call


def format_name(network, number, city, call):
    return " ".join(p for p in (network, number, _title_case(city) if city else "", call) if p)


def rename(lines, upper=False):
    """Rename local stations in place (all caps if upper). Returns the number changed."""
    rows = []
    for i in range(0, len(lines)):
        line = lines[i]
        if not line.startswith("#EXTINF"):
            continue
        meta, title = APC.split_extinf(line)
        attrs = APC.parse_attributes(meta)
        if attrs.get("group-title", "") not in GROUPS:
            continue
        key = " ".join(title.upper().split())
        if key in NAME_FIXES:
            rows.append((i, NAME_FIXES[key], None))
            continue
        parsed = parse(title, attrs.get("tvg-id", ""))
        if parsed:
            rows.append((i, None, parsed))
    # A call sign's city is taken from the other entries when they agree more
    # (fills "CBS (WBBM)" and fixes "NBC (WCAU) LOS ANGELES").
    cities = {}
    for _, _, p in rows:
        if p and p[3] and p[2]:
            cities.setdefault(p[3], Counter())[p[2]] += 1
    changed = 0
    for i, fixed, p in rows:
        if fixed:
            new = fixed
        else:
            network, number, city, call = p
            if call in cities:
                best, n = cities[call].most_common(1)[0]
                if not city or (n >= 2 and n > cities[call][city]):
                    city = best
            new = format_name(network, number, city, call)
        if upper:
            new = new.upper()
        line = lines[i]
        _, title = APC.split_extinf(line)
        if new != title:
            line = APC.set_attribute(line, "tvg-name", new)
            meta, _ = APC.split_extinf(line)
            lines[i] = f"{meta},{new}"
            changed += 1
    return changed


# ------------------------------------------------------------------ Canada
CANADA_GROUP = "CANADA LOCALS"
CANADA_FIXES = (   # (regex, replacement), applied in order to CANADA LOCALS names
    (r"^CTV ATLANTIC \(ATV MONCTON\)$", "CTV MONCTON"),
    (r"^CTV SASKATOON SASKATCHEWAN$", "CTV SASKATOON"),
    (r"\bCITYTV\b", "CITY TV"),
    (r"\bCTV 2\b", "CTV2"),
    (r"\bGLLOBA?L\b", "GLOBAL"),
    (r"\bCALAGRY\b", "CALGARY"),
    (r"\bMONTREALHD\b", "MONTREAL HD"),
)


def rename_canada(lines):
    """Tidy CANADA LOCALS names in place. Returns the number changed."""
    changed = 0
    for i, line in enumerate(lines):
        if not line.startswith("#EXTINF"):
            continue
        meta, title = APC.split_extinf(line)
        if APC.parse_attributes(meta).get("group-title", "") != CANADA_GROUP:
            continue
        new = " ".join(title.split())
        for pattern, repl in CANADA_FIXES:
            new = re.sub(pattern, repl, new, flags=re.I)
        if new != title:
            line = APC.set_attribute(line, "tvg-name", new)
            lines[i] = f"{APC.split_extinf(line)[0]},{new}"
            changed += 1
    return changed


# ------------------------------------------------------------------ SD / HD
TAIL_RE = re.compile(r"\s+(?:SD|HD)$", re.I)


def strip_quality_tail(lines):
    """Drop a separate SD or HD word at the very end of every channel name
    ("GLOBAL CALGARY SD" -> "GLOBAL CALGARY"). Same-name results are kept:
    they're separate streams. Returns the number changed."""
    changed = 0
    for i, line in enumerate(lines):
        if not line.startswith("#EXTINF"):
            continue
        _, title = APC.split_extinf(line)
        new = TAIL_RE.sub("", title)
        if new != title and new.strip():
            line = APC.set_attribute(line, "tvg-name", new)
            lines[i] = f"{APC.split_extinf(line)[0]},{new}"
            changed += 1
    return changed
