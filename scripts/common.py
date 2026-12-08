"""Shared helpers for journal-reviewer-finder scripts (stdlib only).

Network rules (see references/research_playbook.md):
- Generic User-Agent only. Never put the user's (editor's) email in a User-Agent, `mailto=` parameter or any request.
- Only public metadata goes out: DOIs, published reference strings, OpenAlex IDs, person names. Never the manuscript's
  title, abstract or text.
- OpenAlex meters usage (anonymous: about 1,000 credits/day; ID/DOI lookups are free, filter lists cost 1, searches 10).
  Set OPENALEX_API_KEY to use a key. Responses are cached in <work>/cache so re-runs cost nothing.
"""

import hashlib
import json
import os
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from datetime import date
from pathlib import Path

UA = "journal-reviewer-finder/0.1 (scholarly metadata lookup)"
BROWSER_UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 Safari/605.1.15"
OA = "https://api.openalex.org"
CROSSREF = "https://api.crossref.org"

THIS_YEAR = date.today().year


class RateLimited(Exception):
    pass


# ---------------------------------------------------------------- files

def load_json(path, default=None):
    p = Path(path)
    if not p.exists():
        return default
    return json.loads(p.read_text(encoding="utf-8"))


def save_json(path, obj):
    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(p)


# ---------------------------------------------------------------- http

class Http:
    """GET JSON with a disk cache, polite pacing, and 429 handling. Tracks OpenAlex credit headers."""

    def __init__(self, work_dir, min_interval=0.12):
        self.cache = Path(work_dir) / "cache"
        self.cache.mkdir(parents=True, exist_ok=True)
        self.min_interval = min_interval
        self.last = {}
        self.oa_remaining = None
        self.calls = 0
        self.cache_hits = 0

    def _key(self, url):
        return self.cache / (hashlib.sha1(url.encode()).hexdigest() + ".json")

    def get_json(self, url, retries=3, timeout=40, use_cache=True):
        key = self._key(url)
        if use_cache and key.exists():
            self.cache_hits += 1
            return json.loads(key.read_text(encoding="utf-8"))
        host = urllib.parse.urlparse(url).netloc
        for attempt in range(retries + 1):
            wait = self.min_interval - (time.monotonic() - self.last.get(host, 0))
            if wait > 0:
                time.sleep(wait)
            self.last[host] = time.monotonic()
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=timeout) as r:
                    rem = r.headers.get("x-ratelimit-remaining")
                    if rem is not None and "openalex" in host:
                        self.oa_remaining = rem
                    data = json.loads(r.read().decode("utf-8"))
                    self.calls += 1
                    key.write_text(json.dumps(data), encoding="utf-8")
                    return data
            except urllib.error.HTTPError as e:
                if e.code == 404:
                    key.write_text("null", encoding="utf-8")
                    return None
                if e.code == 429:
                    retry_after = e.headers.get("Retry-After")
                    # OpenAlex daily budget exhausted: Retry-After is hours away. Do not hammer; tell the caller.
                    if retry_after and retry_after.isdigit() and int(retry_after) > 120:
                        raise RateLimited(f"{host}: daily limit reached (Retry-After {retry_after}s). "
                                          "Set OPENALEX_API_KEY or continue tomorrow; do not work around it.")
                    if attempt < retries:
                        time.sleep(min(60, 2 ** (attempt + 2)))
                        continue
                    raise RateLimited(f"{host}: HTTP 429 after {retries} retries")
                if e.code in (500, 502, 503, 504) and attempt < retries:
                    time.sleep(2 ** (attempt + 1))
                    continue
                print(f"  ! HTTP {e.code} for {url[:140]}", file=sys.stderr)
                return None
            except (urllib.error.URLError, TimeoutError) as e:
                if attempt < retries:
                    time.sleep(2 ** (attempt + 1))
                    continue
                print(f"  ! network error {e} for {url[:140]}", file=sys.stderr)
                return None
        return None

    def openalex(self, path, **params):
        key = os.environ.get("OPENALEX_API_KEY")
        if key:
            params["api_key"] = key
        q = urllib.parse.urlencode(params, safe=":|,>")
        return self.get_json(f"{OA}/{path.lstrip('/')}" + (f"?{q}" if q else ""))

    def crossref(self, path, **params):
        q = urllib.parse.urlencode(params)
        return self.get_json(f"{CROSSREF}/{path.lstrip('/')}" + (f"?{q}" if q else ""))

    def summary(self):
        s = f"HTTP calls {self.calls}, cache hits {self.cache_hits}"
        if self.oa_remaining is not None:
            s += f", OpenAlex credits remaining today {self.oa_remaining}"
        return s


# ---------------------------------------------------------------- ids

def oa_short(x):
    """'https://openalex.org/A123' -> 'A123'."""
    if not x:
        return None
    return str(x).rstrip("/").rsplit("/", 1)[-1]


def norm_doi(d):
    if not d:
        return None
    d = str(d).strip()
    d = re.sub(r"^(https?://(dx\.)?doi\.org/|doi:\s*)", "", d, flags=re.I)
    d = d.rstrip(".,;)]}>\"'")
    return d.lower() or None


# ---------------------------------------------------------------- names

def strip_accents(s):
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))


def norm_text(s):
    s = strip_accents(s or "").lower()
    s = re.sub(r"[^a-z0-9 ]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def split_name(name):
    """Return (given_tokens, family) from 'Seo Yeon Park', 'Park, Seo Yeon', 'S.-Y. Park', 'S. Y. Park'."""
    name = strip_accents(name or "").strip()
    if not name:
        return [], ""
    if "," in name:
        family, given = [x.strip() for x in name.split(",", 1)]
    else:
        parts = name.split()
        family, given = parts[-1], " ".join(parts[:-1])
        # particles: van, von, de, da, del, di, le, la
        while len(parts) > 2 and parts[-2].lower() in ("van", "von", "de", "da", "del", "di", "le", "la", "der", "den"):
            family = parts[-2] + " " + family
            parts = parts[:-1]
            given = " ".join(parts[:-1])
    given_tokens = [t for t in re.split(r"[\s.\-]+", given) if t]
    return given_tokens, norm_text(family).replace(" ", "")


def name_key(name):
    """Coarse key: family name + first initial. 'Seo Yeon Park' and 'S. Y. Park' -> 'park|s'."""
    given, family = split_name(name)
    return f"{family}|{given[0][0].lower() if given else ''}"


def names_match(a, b):
    """True if two person names can be the same person (family equal, given names compatible).

    'Seo Yeon Park' ~ 'S. Y. Park' ~ 'Seo-Yeon Park' ~ 'Seoyeon Park'. 'Seo Yeon Park' !~ 'Su Yeon Park'.
    Name agreement is never proof of identity: callers must confirm with institution/coauthors/ORCID.
    """
    ga, fa = split_name(a)
    gb, fb = split_name(b)
    if not fa or fa != fb:
        return False
    if not ga or not gb:
        return True
    ja, jb = norm_text("".join(ga)), norm_text("".join(gb))
    full_a = [t for t in ga if len(t) > 1]
    full_b = [t for t in gb if len(t) > 1]
    if full_a and full_b:
        # both have spelled-out given names: compare concatenations (handles Jung-Hoon vs Junghoon)
        ca, cb = norm_text("".join(full_a)).replace(" ", ""), norm_text("".join(full_b)).replace(" ", "")
        return ca == cb or ca.startswith(cb) or cb.startswith(ca)
    # at least one side is initials only: initials must agree as far as both go
    ia = [t[0].lower() for t in ga]
    ib = [t[0].lower() for t in gb]
    n = min(len(ia), len(ib))
    if ia[:n] == ib[:n]:
        return True
    # 'Junghoon' (one token) vs 'J. H.' (two initials)
    return ja[:1] == jb[:1]


INST_STOP = {"the", "of", "and", "at", "for", "inc", "ltd", "gmbh", "co", "corp"}
DEPT_RE = re.compile(r"\b(dept|department|school of|faculty of|division|laboratory|lab|group|program|programme|"
                     r"centre for|center for|institute for|chair of|graduate school)\b", re.I)


def inst_tokens(s):
    return {t for t in norm_text(s).split() if t not in INST_STOP and len(t) > 1}


def inst_core(s):
    """Institution name without department segments and parenthetical acronyms, as a token set."""
    s = re.sub(r"\([^)]*\)", " ", s or "")
    segs = [x for x in re.split(r"[,;/]|\s-\s", s) if x.strip()]
    keep = [x for x in segs if not DEPT_RE.search(x)] or segs
    toks = set()
    for x in keep:
        toks |= inst_tokens(x)
    return toks


def same_institution(a, b):
    """Same institution if the core names have the same words ('Texas A&M University, Dept. of ME' = 'Texas A&M
    University'; 'University of Michigan' != 'Michigan State University'). Abbreviations and translations
    ('KAIST', 'TU Munich') are not recognised: record institutions by their full English name, and still look
    at affiliations yourself."""
    if not a or not b:
        return False
    ta, tb = inst_core(a), inst_core(b)
    return bool(ta) and ta == tb


def title_tokens(s):
    return [t for t in norm_text(s).split() if len(t) > 3]


def title_in_text(title, text, thresh=0.8):
    """Fraction of significant title words that appear in text >= thresh."""
    tt = title_tokens(title)
    if len(tt) < 3:
        return False
    body = set(norm_text(text).split())
    return sum(1 for t in tt if t in body) / len(tt) >= thresh


# ---------------------------------------------------------------- countries and regions
# A candidate's country is the country of their CURRENT institution, as its official page shows it. It is never inferred
# from a person's name, ethnicity or language. These helpers only normalise the recorded country text.

REGIONS = {
    "EAS": ("East Asia", "CN HK MO TW KR JP MN"),
    "SEA": ("Southeast Asia", "SG MY TH VN ID PH BN KH LA MM"),
    "SAS": ("South Asia", "IN PK BD LK NP"),
    "MDE": ("Middle East", "AE SA QA IL TR IR JO KW OM BH LB IQ"),
    "EUR": ("Europe", "GB IE FR DE NL BE LU CH AT IT ES PT SE NO DK FI IS PL CZ SK HU SI HR RS BA ME MK AL GR CY MT "
                      "RO BG EE LV LT UA BY MD RU"),
    "NAM": ("North America", "US CA"),
    "LAM": ("Latin America", "MX BR AR CL CO PE UY EC VE BO PY CR PA CU GT"),
    "OCE": ("Oceania", "AU NZ"),
    "AFR": ("Africa", "ZA EG NG KE MA TN DZ ET GH UG TZ RW SN CM"),
}
REGION_OF = {cc: key for key, (_, ccs) in REGIONS.items() for cc in ccs.split()}
REGION_ALIASES = {"EU": "EUR", "EUROPE": "EUR", "EASTASIA": "EAS", "SOUTHEASTASIA": "SEA", "SOUTHASIA": "SAS",
                  "MIDDLEEAST": "MDE", "NORTHAMERICA": "NAM", "LATINAMERICA": "LAM", "SOUTHAMERICA": "LAM",
                  "OCEANIA": "OCE", "AFRICA": "AFR"}
# the Americas = North + Latin America
REGION_GROUPS = {"AME": ("the Americas", "NAM LAM"), "AMERICAS": ("the Americas", "NAM LAM"),
                 "THEAMERICAS": ("the Americas", "NAM LAM")}

COUNTRY_NAMES = {
    "CN": "China", "HK": "Hong Kong", "MO": "Macao", "TW": "Taiwan", "KR": "Korea", "JP": "Japan", "MN": "Mongolia",
    "SG": "Singapore", "MY": "Malaysia", "TH": "Thailand", "VN": "Vietnam", "ID": "Indonesia", "PH": "Philippines",
    "BN": "Brunei", "KH": "Cambodia", "LA": "Laos", "MM": "Myanmar", "IN": "India", "PK": "Pakistan", "BD": "Bangladesh",
    "LK": "Sri Lanka", "NP": "Nepal", "AE": "United Arab Emirates", "SA": "Saudi Arabia", "QA": "Qatar", "IL": "Israel",
    "TR": "Turkey", "IR": "Iran", "JO": "Jordan", "KW": "Kuwait", "OM": "Oman", "BH": "Bahrain", "LB": "Lebanon",
    "IQ": "Iraq", "GB": "United Kingdom", "IE": "Ireland", "FR": "France", "DE": "Germany", "NL": "Netherlands",
    "BE": "Belgium", "LU": "Luxembourg", "CH": "Switzerland", "AT": "Austria", "IT": "Italy", "ES": "Spain",
    "PT": "Portugal", "SE": "Sweden", "NO": "Norway", "DK": "Denmark", "FI": "Finland", "IS": "Iceland", "PL": "Poland",
    "CZ": "Czechia", "SK": "Slovakia", "HU": "Hungary", "SI": "Slovenia", "HR": "Croatia", "RS": "Serbia",
    "BA": "Bosnia and Herzegovina", "ME": "Montenegro", "MK": "North Macedonia", "AL": "Albania", "GR": "Greece",
    "CY": "Cyprus", "MT": "Malta", "RO": "Romania", "BG": "Bulgaria", "EE": "Estonia", "LV": "Latvia", "LT": "Lithuania",
    "UA": "Ukraine", "BY": "Belarus", "MD": "Moldova", "RU": "Russia", "US": "United States", "CA": "Canada",
    "MX": "Mexico", "BR": "Brazil", "AR": "Argentina", "CL": "Chile", "CO": "Colombia", "PE": "Peru", "UY": "Uruguay",
    "EC": "Ecuador", "VE": "Venezuela", "BO": "Bolivia", "PY": "Paraguay", "CR": "Costa Rica", "PA": "Panama",
    "CU": "Cuba", "GT": "Guatemala", "AU": "Australia", "NZ": "New Zealand", "ZA": "South Africa", "EG": "Egypt",
    "NG": "Nigeria", "KE": "Kenya", "MA": "Morocco", "TN": "Tunisia", "DZ": "Algeria", "ET": "Ethiopia", "GH": "Ghana",
    "UG": "Uganda", "TZ": "Tanzania", "RW": "Rwanda", "SN": "Senegal", "CM": "Cameroon",
}
_COUNTRY_ALIASES = {
    "peoplesrepublicofchina": "CN", "prchina": "CN", "prc": "CN", "mainlandchina": "CN", "chn": "CN",
    "southkorea": "KR", "republicofkorea": "KR", "korearepublicof": "KR", "kor": "KR", "rok": "KR",
    "usa": "US", "unitedstatesofamerica": "US", "us": "US", "america": "US",
    "uk": "GB", "greatbritain": "GB", "england": "GB", "scotland": "GB", "wales": "GB", "northernireland": "GB",
    "gbr": "GB", "deu": "DE", "fra": "FR", "jpn": "JP", "ita": "IT", "esp": "ES", "can": "CA", "aus": "AU",
    "czechrepublic": "CZ", "turkiye": "TR", "russianfederation": "RU",
    "uae": "AE", "holland": "NL", "thenetherlands": "NL", "macau": "MO",
    "republicofchinataiwan": "TW", "islamicrepublicofiran": "IR", "republicofireland": "IE",
}
_BY_NAME = {re.sub(r"[^a-z]", "", strip_accents(v).lower()): k for k, v in COUNTRY_NAMES.items()}


def country_code(text):
    """ISO 3166 alpha-2 code from recorded country text ('China', 'Hong Kong SAR, China', 'Republic of Korea', 'USA',
    'KR'); None if unknown. Looks only at the country field, never at a person's name."""
    if not text:
        return None
    raw = strip_accents(str(text)).strip()
    if re.fullmatch(r"[A-Za-z]{2}", raw) and raw.upper() in COUNTRY_NAMES:
        return raw.upper()
    low = raw.lower()
    for pat, cc in (("hong kong", "HK"), ("macao", "MO"), ("macau", "MO"), ("taiwan", "TW")):
        if pat in low:                      # before 'China': 'Hong Kong SAR, China' is HK
            return cc
    for part in [low] + [p for p in reversed(re.split(r"[,;/()]", low)) if p.strip()]:
        key = re.sub(r"[^a-z]", "", part)
        if key in _COUNTRY_ALIASES:
            return _COUNTRY_ALIASES[key]
        if key in _BY_NAME:
            return _BY_NAME[key]
        if key == "korea":
            return "KR"
    return None


def region_spec(x):
    """Parse one entry of region_balance.want: a country ('KR', 'Korea'), a region key or name ('EUR', 'Europe'), or
    'the Americas'. Returns (label, set of country codes) or None."""
    key = re.sub(r"[^A-Za-z]", "", str(x or "")).upper()
    if not key:
        return None
    if key in REGION_GROUPS:
        label, regs = REGION_GROUPS[key]
        return label, {cc for r in regs.split() for cc in REGIONS[r][1].split()}
    key = REGION_ALIASES.get(key, key)
    if key in REGIONS:
        return REGIONS[key][0], set(REGIONS[key][1].split())
    cc = country_code(x)
    return (f"{COUNTRY_NAMES[cc]} ({cc})", {cc}) if cc else None


def region_name(cc):
    return REGIONS[REGION_OF[cc]][0] if cc in REGION_OF else "other"


def openalex_country_filter(codes):
    """'KR|US|DE' for an OpenAlex `authorships.institutions.country_code` filter, from codes or region keys."""
    out = []
    for x in codes:
        spec = region_spec(x)
        if spec:
            out += sorted(spec[1])
    return "|".join(dict.fromkeys(out))
