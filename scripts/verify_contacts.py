#!/usr/bin/env python3
"""Independent check of the research: does each cited page really show the email, phone and position recorded?

usage: python3 -I verify_contacts.py <work_dir> [--only C03,C07]

reads/writes <work>/candidates.json   adds `verification` = {email, phone, position, homepage} per candidate
Each value: exact | fuzzy | brace_list | not_found | blocked | dead | error | no_source | none
  exact/fuzzy/brace_list = the value is on the cited page (fuzzy: obfuscated or partly matching; look once)
  not_found = page fetched but the value is not on it -> fix the record or find a page that shows it
  blocked   = 401/403/429 or bot wall; cannot tell -> keep, but say "not independently confirmed"
Only the cited public URLs are fetched. Nothing from the manuscript is sent.
"""

import argparse
import base64
import html
import io
import re
import shutil
import ssl
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import BROWSER_UA, load_json, save_json  # noqa: E402

_cache, _last = {}, {}


def _throttle(url):
    host = urllib.parse.urlparse(url).netloc
    wait = 0.7 - (time.monotonic() - _last.get(host, 0))
    if wait > 0:
        time.sleep(wait)
    _last[host] = time.monotonic()


def _curl(url):
    if not shutil.which("curl"):
        return "error", b"", ""
    out = subprocess.run(["curl", "-sL", "-m", "30", "-A", BROWSER_UA, "-w", "\n%{http_code}|%{content_type}", url],
                         capture_output=True, timeout=45)
    body, _, tail = out.stdout.rpartition(b"\n")
    code, _, ctype = tail.decode("latin1").partition("|")
    if not code.isdigit() or code == "000":
        return "error", b"", ""
    return ("ok" if code == "200" else f"http_{code}"), body, ctype.lower()


def decode_html(body, ctype=""):
    """Decode with the charset the server or the page declares (many Chinese and Korean university pages are GBK or
    EUC-KR); fall back to UTF-8, then GB18030, so that non-ASCII titles such as 讲师 can be matched."""
    m = re.search(r"charset=([\w-]+)", ctype or "", re.I) or re.search(rb"<meta[^>]+charset=[\"']?([\w-]+)", body[:4096], re.I)
    names = [m.group(1).decode("latin1") if isinstance(m.group(1), bytes) else m.group(1)] if m else []
    for enc in names + ["utf-8", "gb18030"]:
        try:
            return body.decode(enc)
        except (LookupError, UnicodeDecodeError):
            continue
    return body.decode("utf-8", "ignore")


def fetch(url):
    if url in _cache:
        return _cache[url]
    _throttle(url)
    req = urllib.request.Request(url, headers={"User-Agent": BROWSER_UA, "Accept": "text/html,application/pdf,*/*"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            res = ("ok", r.read(), (r.headers.get("content-type") or "").lower())
    except urllib.error.HTTPError as e:
        res = (f"http_{e.code}", b"", "")
    except (urllib.error.URLError, ssl.SSLError, TimeoutError, ConnectionError) as e:
        res = _curl(url) if "SSL" in str(e) or "CERTIFICATE" in str(e).upper() else ("dead" if "Name or service" in str(e)
                                                                                     or "nodename" in str(e) else "error", b"", "")
    except Exception:  # noqa: BLE001
        res = ("error", b"", "")
    _cache[url] = res
    return res


def _cf(hexstr):
    try:
        b = bytes.fromhex(hexstr)
        return "".join(chr(c ^ b[0]) for c in b[1:])
    except Exception:  # noqa: BLE001
        return ""


def page_text(url):
    status, body, ctype = fetch(url)
    if status != "ok":
        return status, ""
    if "pdf" in ctype or url.lower().split("?")[0].endswith(".pdf") or body[:5] == b"%PDF-":
        try:
            if shutil.which("pdftotext"):
                out = subprocess.run(["pdftotext", "-enc", "UTF-8", "-", "-"], input=body, capture_output=True, timeout=60)
                return "ok", out.stdout.decode("utf-8", "ignore")
            from pypdf import PdfReader
            return "ok", "\n".join((p.extract_text() or "") for p in PdfReader(io.BytesIO(body)).pages)
        except Exception:  # noqa: BLE001
            return "error", ""
    raw = decode_html(body, ctype)
    extra = " ".join(_cf(m) for m in re.findall(r'data-cfemail="([0-9a-fA-F]+)"', raw))
    extra += " " + " ".join(urllib.parse.unquote(m) for m in re.findall(r"mailto:([^\"'?>\s]+)", raw))
    extra += " " + " ".join(urllib.parse.unquote(m) for m in re.findall(r"tel:([^\"'>]+)", raw))
    for m in re.findall(r'data-md5="([A-Za-z0-9+/=]{12,})"', raw):
        try:
            extra += " " + base64.b64decode(m + "=" * (-len(m) % 4)).decode("utf-8", "ignore")
        except Exception:  # noqa: BLE001
            pass
    return "ok", html.unescape(re.sub(r"<[^>]+>", " ", raw)) + " " + extra + " " + html.unescape(raw)


def companion_urls(url):
    """Pages whose HTML hides author emails but whose PDF shows them (arXiv abstract, MDPI article)."""
    u = (url or "").split("#")[0]
    if "arxiv.org/abs/" in u:
        return [u.replace("/abs/", "/pdf/")]
    if re.match(r"https?://(www\.)?mdpi\.com/\d{4}-\d{3}[\dXx]/\d+/\d+/\d+/?$", u):
        return [u.rstrip("/") + "/pdf"]
    return []


def text_with_companions(url, found):
    """Fetch url; if `found(text)` is falsy, try its companion PDF. Returns (status, hit)."""
    st, text = page_text(url)
    hit = found(text) if st == "ok" else None
    if not hit:
        for alt in companion_urls(url):
            st2, t2 = page_text(alt)
            if st2 == "ok":
                hit = found(t2)
                if st != "ok":
                    st = st2
                if hit:
                    break
    return st, hit


def _deob(t):
    t = t.lower()
    t = re.sub(r"\s*[\[\(\{<]\s*(at|@)\s*[\]\)\}>]\s*", "@", t)
    t = re.sub(r"\s*[\[\(\{<]\s*dot\s*[\]\)\}>]\s*", ".", t)
    t = re.sub(r"\s*_at_\s*", "@", t)
    t = re.sub(r"\s*_dot_\s*", ".", t)
    t = re.sub(r"\s+at\s+", "@", t)
    t = re.sub(r"\s+dot\s+", ".", t)
    t = re.sub(r"\s*remove[-_ ]?(this|me)\.?\s*", "", t)
    return t.replace(" @ ", "@")


def email_on(text, email):
    low = text.lower()
    if email in low or email in re.sub(r"\s+", "", low) or email in _deob(low):
        return "exact"
    local, _, dom = email.partition("@")
    for m in re.finditer(r"\{([^}]{1,200})\}\s*@\s*([\w.\-]+)", low):
        if m.group(2) == dom and local in [x.strip() for x in m.group(1).split(",")]:
            return "brace_list"
    if re.search(re.escape(local) + r"[^\w]{0,12}" + re.escape(dom.split(".")[0]), _deob(low)):
        return "fuzzy"
    return None


def phone_on(text, phone):
    main = re.split(r"(?i)\s*(?:ext\.?|extension|x)\s*\d+\s*$", phone.strip())[0]
    digits = re.sub(r"\D", "", main)
    if len(digits) < 7:
        return None
    page = re.sub(r"[\s\-.()/‐-― ]", "", text)
    tail = digits[-8:]
    if tail in page:
        return "exact"
    return "fuzzy" if digits[-7:] in page else None


def position_on(text, quote):
    squash = lambda s: " ".join(re.sub(r"[^\w]+", " ", html.unescape(s or "").lower()).split())  # noqa: E731
    page, q = squash(text), squash(quote)
    if not q:
        return None
    if q in page:
        return "exact"
    words = [w for w in q.split() if len(w) > 2]
    return "fuzzy" if words and sum(1 for w in words if w in page) / len(words) >= 0.7 else None


def verdict(status, hit):
    if status != "ok":
        return "blocked" if re.match(r"http_(401|403|429|999|5\d\d)", status) else ("dead" if status in ("dead", "http_404", "http_410") else "error")
    return hit or "not_found"


def check(c):
    v = {}
    email, src = (c.get("email") or "").strip().lower(), c.get("email_source")
    if not email:
        v["email"] = "none"
    elif not src:
        v["email"] = "no_source"
    else:
        st, hit = text_with_companions(src, lambda t: email_on(t, email))
        v["email"] = verdict(st, hit)
    phone, psrc = c.get("phone"), c.get("phone_source")
    if not phone:
        v["phone"] = "none"
    elif not psrc:
        v["phone"] = "no_source"
    else:
        st, hit = text_with_companions(psrc, lambda t: phone_on(t, phone))
        v["phone"] = verdict(st, hit)
    pos, possrc = c.get("position_title"), c.get("position_source")
    if not pos:
        v["position"] = "none"
    elif not possrc:
        v["position"] = "no_source"
    else:
        st, text = page_text(possrc)
        v["position"] = verdict(st, position_on(text, pos) if st == "ok" else None)
    hp = c.get("homepage")
    if hp:
        v["homepage"] = verdict(fetch(hp)[0], "ok")
    return v


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("work_dir")
    ap.add_argument("--only", default="", help="comma-separated candidate ids")
    args = ap.parse_args()
    work = Path(args.work_dir)
    cands = load_json(work / "candidates.json")
    if cands is None:
        sys.exit("no candidates.json")
    only = {x.strip() for x in args.only.split(",") if x.strip()}
    problems = []
    for c in cands:
        if only and c.get("id") not in only:
            continue
        c["verification"] = check(c)
        bad = {k: v for k, v in c["verification"].items() if v in ("not_found", "no_source", "dead", "error")}
        if bad:
            problems.append((c.get("id"), c.get("full_name"), bad))
    save_json(work / "candidates.json", cands)
    tally = {}
    for c in cands:
        for k, v in (c.get("verification") or {}).items():
            tally.setdefault(k, {}).setdefault(v, 0)
            tally[k][v] += 1
    for k, d in tally.items():
        print(f"{k:9s} " + ", ".join(f"{v} {n}" for v, n in sorted(d.items())))
    if problems:
        print("\nfix these (value not on cited page, missing source, or dead link):")
        for cid, name, bad in problems:
            print(f"  {cid} {name}: {bad}")
    else:
        print("\nno problems: every recorded value was found on its cited page or the page blocked automated access.")


if __name__ == "__main__":
    main()
