#!/usr/bin/env python3
"""Rank candidates and write the editor-facing report (Markdown) and spreadsheet (Excel).

usage: python3 -I build_outputs.py <work_dir> --out <out_dir> [--target 15] [--first-wave 5] [--anchors 1]
                                   [--fit-min 50] [--young-years 10]

reads   <work>/candidates.json, <work>/manuscript_profile.json, <work>/reference_authors.json (optional)
writes  <out>/reviewer_recommendations.md, <out>/reviewer_recommendations.xlsx

Ranking (references/criteria.md): priority = stage points + reference points + journal points + 0.30 x fit
  stage: early_faculty 50, early_researcher 45, unknown 20, mid 25, senior 15
  reference link: lead (first/last author of a cited work) 20, coauthor of a cited work 14, network 8, none 0
  journal: settings.journal_points (10) for a recent paper in a *preferred* journal the editor named
  fit = 0.5 topic + 0.3 method + 0.2 recency (each 0-100, rated with evidence)
Sections, in order of precedence: excluded (incl. an "exclude" COI item, e.g. lab member of an opposed reviewer) >
COI-flagged > PhD students > partial fit (< fit-min) > no recent paper in a *required* journal > no usable email >
recommended. The first wave takes early-career candidates plus `anchors` mid/senior expert(s), covers every core
expertise area (profile core_expertise = A, B, C; candidate `covers`) when the pool allows, and has at most one person
per institution and one per cited-paper group.
Regional balance (profile settings.region_balance, mode wave|list): at most `max_per_country` per country and
`authors_country_cap` from the authors' country in the first wave, and at least one person from each `want` region when
a recommended candidate there can join without breaking expertise coverage, COI or the diversity rules. In list mode the
top-`target` list applies the same caps scaled by target / first wave (2 x 15/5 = 6). Country = the current
institution's country as recorded (`country`), never inferred from names.
"""

import argparse
import math
import re
import sys
from collections import Counter
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (THIS_YEAR, country_code, load_json, names_match, region_name, region_spec,  # noqa: E402
                    same_institution)

STAGE_PTS = {"early_faculty": 50, "early_researcher": 45, "mid": 25, "senior": 15, "unknown": 20, "phd_student": 30}
STAGE_LABEL = {"early_faculty": "Young faculty", "early_researcher": "Postdoc / early researcher", "mid": "Mid-career",
               "senior": "Senior", "unknown": "Stage unknown", "phd_student": "PhD student"}
REF_PTS = {"lead": 20, "coauthor": 14, "network": 8, "none": 0}
REF_LABEL = {"lead": "Lead author of cited work", "coauthor": "Coauthor of cited work", "network": "Cites key refs",
             "none": "-"}
EARLY = {"early_faculty", "early_researcher"}
OK_CHECK = {"exact", "fuzzy", "brace_list", "manual", "decoded"}
# a full Professor title (not assistant/associate/adjunct/visiting/research...), in English, Chinese or Korean
FULL_PROF_RE = re.compile(r"^(?!.*\b(?:assistant|associate|adjunct|visiting|research|emerit\w*|honorary|clinical|"
                          r"affiliate|guest|courtesy)\b).*\bprofessor\b|(?<![副理座职])教授|(?<![부조임빙예구])교수", re.I)
LETTERS = "ABCDEF"


def num(x, default=0.0):
    try:
        return float(x)
    except (TypeError, ValueError):
        return default


# ---------------------------------------------------------------- context: core areas, named journals

def make_ctx(profile):
    settings = profile.get("settings") or {}
    areas = [(LETTERS[i], str(t)) for i, t in enumerate((profile.get("core_expertise") or [])[:len(LETTERS)])]
    js = []
    for j in profile.get("journals") or []:
        j = {"name": j} if isinstance(j, str) else j
        js.append({"short": j.get("short") or j.get("name"), "name": j.get("oa_name") or j.get("name"),
                   "mode": "required" if j.get("mode") == "required" else "preferred"})
    yrs = int(settings.get("journal_years") or 5)
    rb = settings.get("region_balance") or {}
    rmode = str(rb.get("mode") or "none").lower()
    want = []
    for x in rb.get("want") or []:
        spec = region_spec(x)
        if spec:
            want.append(spec)
        else:
            print(f"  ! region_balance.want: unknown country or region '{x}' (use ISO codes such as KR, or EUR, NAM, "
                  "EAS, SEA, SAS, MDE, LAM, OCE, AFR, AME)", file=sys.stderr)
    mx = int(rb.get("max_per_country") or 2)
    region = {"mode": rmode if rmode in ("wave", "list") else "none", "max": mx,
              "authors_cap": int(rb["authors_country_cap"]) if rb.get("authors_country_cap") is not None else mx,
              "want": want,
              "authors_cc": sorted({cc for a in profile.get("authors") or [] for cc in [country_code(a.get("country"))]
                                    if cc})}
    return {"areas": areas, "journals": js, "region": region, "prefs": profile.get("preferences") or {},
            "yfp": str(settings.get("young_full_professor") or "mid").lower(), "young": 10,
            "required": [j["short"] for j in js if j["mode"] == "required"],
            "preferred": [j["short"] for j in js if j["mode"] == "preferred"],
            "require_all": str(settings.get("journal_require") or "any").lower() == "all",
            "journal_pts": num(settings.get("journal_points"), 10), "window": f"{THIS_YEAR - yrs}-{THIS_YEAR}"}


def cc(c):
    """ISO code of the candidate's current institution's country (from the recorded `country` field)."""
    return country_code(c.get("country"))


def cap_for(code, region, scale=1.0):
    if region["mode"] == "none" or not code:
        return 10 ** 6
    m = region["max"]
    if code in region["authors_cc"]:
        m = min(m, region["authors_cap"])
    return math.ceil(m * scale)


def dist(group):
    n = Counter(cc(c) or "?" for c in group)
    return " · ".join(f"{k} {v}" for k, v in sorted(n.items(), key=lambda kv: (-kv[1], kv[0]))) or "-"


def region_dist(group):
    n = Counter(region_name(cc(c)) if cc(c) else "unknown" for c in group)
    return " · ".join(f"{k} {v}" for k, v in sorted(n.items(), key=lambda kv: (-kv[1], kv[0]))) or "-"


def journal_criterion(ctx):
    pref = ctx["prefs"].get("journals") or {}
    src = f" ({pref['source']})" if pref.get("source") else ""
    if ctx["journals"]:
        def names(lst):
            return ", ".join(lst) if len(lst) <= 4 else f"{len(lst)} journals (see Method)"
        parts = []
        if ctx["required"]:
            parts.append(f"required: {names(ctx['required'])}" + (
                " (all of them)" if ctx["require_all"] else (" (any one qualifies)" if len(ctx["required"]) > 1 else "")))
        if ctx["preferred"]:
            parts.append(f"strongly preferred: {names(ctx['preferred'])}")
        return "; ".join(parts) + f"; papers {ctx['window']}" + src
    if pref.get("choice") == "none":
        return "none" + src
    return "none applied (the editor was not asked)"


def region_criterion(ctx):
    r, pref = ctx["region"], ctx["prefs"].get("region") or {}
    src = f" ({pref['source']})" if pref.get("source") else ""
    if r["mode"] == "none":
        return ("none" + src) if pref else "none applied (the editor was not asked)"
    s = f"at most {r['max']} per country"
    if r["authors_cc"]:
        s += (f", at most {r['authors_cap']} from the authors' country ({', '.join(r['authors_cc'])})"
              if r["authors_cap"] < r["max"] else f" (authors' country: {', '.join(r['authors_cc'])})")
    else:
        s += " (authors' country not recorded: set authors[].country)"
    if r["want"]:
        s += "; at least one from each of " + ", ".join(label for label, _ in r["want"])
    s += " in the first wave" + ("; the top list applies the same caps scaled to its size" if r["mode"] == "list" else "")
    return s + src


def covers(c):
    return sorted({str(x).strip().upper()[:1] for x in c.get("covers") or [] if str(x).strip()})


def journal_hits(c):
    """{journal short name: (n papers, latest year)} for papers in the named journals within the window."""
    rec = (c.get("journal_record") or {}).get("journals") or {}
    return {k: (int(v.get("n") or 0), v.get("latest")) for k, v in rec.items() if int(v.get("n") or 0) > 0}


def journal_checked(c):
    return bool((c.get("journal_record") or {}).get("journals"))


def meets_required(c, ctx):
    if not ctx["required"]:
        return True
    hit = set(journal_hits(c)) & set(ctx["required"])
    return hit == set(ctx["required"]) if ctx["require_all"] else bool(hit)


def journal_text(c, limit=None):
    h = sorted(journal_hits(c).items(), key=lambda kv: -kv[1][0])
    parts = [f"{k} {n}" + (f" (latest {y})" if y else "") for k, (n, y) in h]
    if limit and len(parts) > limit:
        parts = parts[:limit] + [f"+{len(parts) - limit} more"]
    return "; ".join(parts)


def opposed_notes(c):
    return [i for i in (c.get("coi") or {}).get("items") or [] if str(i.get("type", "")).startswith("opposed")
            and i.get("severity") != "exclude"]


def exclusion_reason(c):
    if c.get("excluded"):
        return c["excluded"]
    for i in (c.get("coi") or {}).get("items") or []:
        if i.get("severity") == "exclude":
            return f"{i.get('type')}: {i.get('detail')}"
    return None


def score(c, ctx):
    f = c.get("fit") or {}
    fit = round(0.5 * num(f.get("topic")) + 0.3 * num(f.get("method")) + 0.2 * num(f.get("recency")))
    stage = c.get("career_stage") if c.get("career_stage") in STAGE_PTS else "unknown"
    c.pop("_stage_note", None)
    phd = c.get("phd_year")
    if (ctx["yfp"] == "early" and stage == "mid" and str(phd or "").isdigit()
            and THIS_YEAR - int(phd) <= ctx["young"] and FULL_PROF_RE.search(c.get("position_title") or "")):
        stage = "early_faculty"
        c["_stage_note"] = "full Professor with a recent PhD, counted as young faculty (editor setting)"
    level = (c.get("reference_link") or {}).get("level") or "none"
    jpts = ctx["journal_pts"] if set(journal_hits(c)) & set(ctx["preferred"]) else 0
    pr = STAGE_PTS[stage] + REF_PTS.get(level, 0) + jpts + 0.30 * fit
    return fit, round(pr, 1), stage, level, jpts


def usable_email(c):
    if not c.get("email") or not c.get("email_source"):
        return False
    return (c.get("verification") or {}).get("email") not in ("not_found", "dead")


def check_mark(v):
    return {"exact": "verified on page", "fuzzy": "on page (obfuscated/partial)", "brace_list": "on page ({a,b}@ form)",
            "manual": "checked by hand (see verification_manual)",
            "decoded": "page hides it; decoded with the site's own decoder (verification_manual)",
            "encrypted": "page encrypts the address; not re-checked",
            "blocked": "page blocks bots, not re-checked", "not_found": "NOT found on cited page", "dead": "source link dead",
            "error": "could not fetch", "no_source": "no source", "none": "-"}.get(v or "", "not re-checked")


def warnings_for(c, young, ctx):
    w = []
    st, phd = c.get("career_stage"), c.get("phd_year")
    if phd:
        yrs = THIS_YEAR - int(phd)
        if st in EARLY and yrs > young and "reason" not in (c.get("stage_basis") or "").lower():
            w.append(f"PhD {phd} is {yrs} years ago (> {young}); early-career needs a stated reason in stage_basis")
        if st in ("mid", "senior") and yrs <= young and re.search(r"assistant|lecturer|junior|postdoc|research fellow|"
                                                                  r"research scientist", c.get("position_title") or "", re.I):
            w.append(f"PhD {phd} ({yrs} years ago) with title '{c.get('position_title')}': stage may be early")
    if c.get("career_stage") and c["career_stage"] != "unknown" and not c.get("stage_basis"):
        w.append("career stage has no stated basis")
    if c.get("email") and not c.get("email_source"):
        w.append("email has no source URL (not shown as usable)")
    if c.get("phone") and not c.get("phone_source"):
        w.append("phone has no source URL")
    # records added only to show an evident COI (same institution, the authors' coauthors) are not researched:
    # skip the research checks for them
    fit = c.get("fit") or {}
    placeholder = ((c.get("coi") or {}).get("status") == "flagged" and not c.get("relevant_works")
                   and not (fit.get("topic") or fit.get("method")))
    if placeholder:
        return w
    if not c.get("relevant_works"):
        w.append("no relevant works listed")
    if ctx["areas"] and not covers(c):
        w.append("no core-area tags (covers)")
    if ctx["region"]["mode"] != "none" and not cc(c):
        w.append(f"country '{c.get('country') or ''}' not recognised (regional balance needs the current "
                 "institution's country)")
    if ctx["journals"] and not journal_checked(c):
        w.append("papers in the named journals not checked (" + ((c.get("journal_record") or {}).get("note")
                                                                  or "run journal_authors.py check") + ")")
    return w


def assign(cands, fit_min, young, ctx):
    sections = {k: [] for k in ("recommended", "coi", "students", "backup", "journal", "contact", "excluded")}
    for c in cands:
        c["_fit"], c["_priority"], c["_stage"], c["_level"], c["_jpts"] = score(c, ctx)
        c["_warn"] = warnings_for(c, young, ctx)
        c["_excluded"] = exclusion_reason(c)
        if c["_excluded"]:
            sections["excluded"].append(c)
        elif (c.get("coi") or {}).get("status") == "flagged":
            sections["coi"].append(c)
        elif c["_stage"] == "phd_student":
            sections["students"].append(c)
        elif c["_fit"] < fit_min:
            sections["backup"].append(c)
        elif not meets_required(c, ctx):
            sections["journal"].append(c)
        elif not usable_email(c):
            sections["contact"].append(c)
        else:
            sections["recommended"].append(c)
    key = lambda c: (-c["_priority"], -c["_fit"], c.get("full_name") or "")  # noqa: E731
    for k in sections:
        sections[k].sort(key=key)
    for i, c in enumerate(sections["recommended"], 1):
        c["_rank"] = i
    return sections


def same_group(a, b):
    """Recorded same-lab relation (current lab, former student/advisor), which survives moves between institutions."""
    return (any(names_match(x, b.get("full_name") or "") for x in a.get("same_group_as") or []) or
            any(names_match(x, a.get("full_name") or "") for x in b.get("same_group_as") or []))


def conflicts(a, b):
    if same_institution(a.get("institution"), b.get("institution")) or same_group(a, b):
        return True
    ra = set((a.get("reference_link") or {}).get("refs") or [])
    rb = set((b.get("reference_link") or {}).get("refs") or [])
    return bool(ra & rb)


def first_wave(rec, n, anchors, target, areas, region, everyone=()):
    """Pick the first invitations.
    1. for each core area, the best-ranked early-career person in the main list who covers it;
    2. remaining early-career slots by rank;
    3. `anchors` mid/senior expert(s), preferring one who covers a still-uncovered area, then by fit. The anchor may
       come from the reserve list, because a strongly early-career main list often has no mid/senior person at all;
    4. top up from the main list (with a regional balance, also from the reserve);
    5. if an area is still uncovered, swap in the best-ranked recommended person who covers it for the lowest-ranked
       pick whose areas the others still cover;
    6. regional targets: for each wanted region with nobody in the wave, swap in its best-ranked recommended person for
       a pick from the most-represented country, keeping coverage, the anchor and the other targets.
    Always at most one per institution, one per cited-paper group, and one per recorded research group. The regional
    caps are kept in steps 1-4 and 6; expertise coverage (step 5) may exceed them, and the report says so.
    Returns (picks, notes)."""
    top = rec[:target]
    letters = [a for a, _ in areas]
    picked, notes = [], []
    on = region["mode"] != "none"

    def free(c, group=None):
        group = picked if group is None else group
        return c not in group and not any(conflicts(c, p) for p in group)

    def fits(c, group=None):
        group = picked if group is None else group
        code = cc(c)
        return not (on and code) or sum(1 for p in group if cc(p) == code) < cap_for(code, region)

    def covered(group=None):
        return {a for p in (picked if group is None else group) for a in covers(p)}

    def n_exp(group):
        return sum(1 for p in group if p["_stage"] in ("mid", "senior"))

    early = [c for c in top if c["_stage"] in EARLY]
    other = [c for c in rec if c["_stage"] in ("mid", "senior")]
    for a in letters:
        if a in covered() or len(picked) >= n - anchors:
            continue
        c = next((c for c in early if a in covers(c) and free(c) and fits(c)), None)
        if c:
            picked.append(c)
    for c in early:
        if len(picked) >= n - anchors:
            break
        if free(c) and fits(c):
            picked.append(c)
    for _ in range(anchors):
        if len(picked) >= n:
            break
        unc = set(letters) - covered()
        pool = sorted((c for c in other if free(c)),
                      key=lambda c: (not fits(c), -len(unc & set(covers(c))), -c["_fit"], c["_rank"]))
        # an anchor that breaks a regional cap is taken only if it covers a missing area
        if pool and (fits(pool[0]) or unc & set(covers(pool[0]))):
            picked.append(pool[0])
    for c in top + (rec[target:] if on else []):
        if len(picked) >= n:
            break
        if free(c) and fits(c):
            picked.append(c)
    for a in letters:
        if a in covered():
            continue
        opts = [c for c in rec if a in covers(c) and c not in picked]
        if len(picked) < n:
            c = next((c for c in opts if free(c) and fits(c)), None) or next((c for c in opts if free(c)), None)
            if c:
                picked.append(c)
                continue
        done = False
        for need_fit in (True, False):              # prefer a swap that keeps the regional caps
            for c in opts:
                for victim in sorted(picked, key=lambda p: -p["_rank"]):
                    rest = [p for p in picked if p is not victim]
                    if set(covers(victim)) - covered(rest) or not free(c, rest) or (need_fit and not fits(c, rest)):
                        continue
                    if anchors and n_exp(rest + [c]) < min(anchors, n_exp(picked)):
                        continue
                    picked.remove(victim)
                    picked.append(c)
                    done = True
                    break
                if done:
                    break
            if done:
                break
    if on:
        for label, codes in region["want"]:
            if any(cc(p) in codes for p in picked):
                continue
            here = [c for c in rec if cc(c) in codes]
            done = False
            for c in (c for c in here if c not in picked):
                if len(picked) < n and free(c) and fits(c):
                    picked.append(c)
                    done = True
                    break
                count = Counter(cc(p) for p in picked)
                for victim in sorted(picked, key=lambda p: (-count[cc(p)], -p["_rank"])):
                    rest = [p for p in picked if p is not victim]
                    if set(covers(victim)) - covered(rest) - set(covers(c)):
                        continue                    # would uncover an expertise area
                    if not free(c, rest) or not fits(c, rest):
                        continue
                    if anchors and n_exp(rest + [c]) < min(anchors, n_exp(picked)):
                        continue
                    if any(any(cc(p) in w for p in picked) and not any(cc(p) in w for p in rest + [c])
                           for _, w in region["want"]):
                        continue                    # would lose another regional target
                    picked.remove(victim)
                    picked.append(c)
                    done = True
                    break
                if done:
                    break
            if not done:
                k = sum(1 for c in everyone if cc(c) in codes)
                notes.append(f"⚠ No one from {label} in the first wave: " + (
                    f"{len(here)} recommended candidate(s) there, but each would break an expertise-area, COI or "
                    "diversity rule" if here else
                    f"no recommended candidate there (fit ≥ 50, usable email, no COI flag); researched {k} from there")
                    + ". Research more people from there (Steps 3-5) rather than relax a rule.")
        count = Counter(cc(p) for p in picked if cc(p))
        for code, k in sorted(count.items()):
            if k > cap_for(code, region):
                notes.append(f"⚠ The first wave has {k} from {code} (cap {cap_for(code, region)}): needed to cover "
                             "an expertise area that no one else eligible covers.")
        if len(picked) < n:
            notes.append(f"⚠ The first wave has only {len(picked)} of {n}: no further recommended candidate fits the "
                         "regional caps and the diversity rules. Research people from other countries.")
        unknown = [p.get("full_name") for p in picked if not cc(p)]
        if unknown:
            notes.append("⚠ Country not recorded for: " + ", ".join(unknown) + " (not counted in the regional caps).")
    picked.sort(key=lambda c: c["_rank"])
    for c in picked:
        c["_wave"] = True
    return picked, notes


def list_balance(rec, target, region, n_wave):
    """List mode: the top-`target` list keeps the first-wave caps scaled to its size and has at least one person from
    each wanted region when one is recommended. People moved out stay in the reserve, ranked by priority.
    Returns (new order, notes, size of the top list)."""
    if region["mode"] != "list":
        return rec, [], target
    scale = target / max(1, n_wave)
    top, over, notes = [], [], []
    for c in rec:
        code = cc(c)
        if len(top) < target and sum(1 for p in top if cc(p) == code and code) < cap_for(code, region, scale):
            top.append(c)
        else:
            if len(top) < target:
                c["_region_note"] = (f"moved to the reserve by the regional cap ({cap_for(code, region, scale)} from "
                                     f"{code} in the top {target})")
            over.append(c)
    for label, codes in region["want"]:
        if any(cc(p) in codes for p in top):
            continue
        c = next((c for c in over if cc(c) in codes), None)
        if not c:
            continue                                # the first-wave note reports the shortfall
        over.remove(c)
        if len(top) >= target:
            count = Counter(cc(p) for p in top)
            keep = [w for _, w in region["want"] if any(cc(p) in w for p in top)]
            victims = [p for p in top if all(any(cc(q) in w for q in top if q is not p) for w in keep)]
            victim = sorted(victims, key=lambda p: (-count[cc(p)], -top.index(p)))[0]
            top.remove(victim)
            victim["_region_note"] = f"moved to the reserve so that {label} is represented in the top {target}"
            over.append(victim)
        c["_region_note"] = f"moved up so that {label} is represented in the top {target}"
        top.append(c)
    key = lambda c: (-c["_priority"], -c["_fit"], c.get("full_name") or "")  # noqa: E731
    order = sorted(top, key=key) + sorted(over, key=key)
    for i, c in enumerate(order, 1):
        c["_rank"] = i
    n_moved = sum(1 for c in over if c.get("_region_note"))
    if n_moved:
        notes.append(f"Regional balance moved {n_moved} candidate(s) from the top {target} to the reserve "
                     "(see each person's details).")
    if len(top) < target and over:
        notes.append(f"⚠ Only {len(top)} candidates fit the regional caps in the top {target}; the rest are in the "
                     "reserve. Research people from other countries to fill the list.")
    return order, notes, len(top)


def coverage_lines(group, areas, label):
    out = []
    for a, text in areas:
        who = [p.get("full_name") for p in group if a in covers(p)]
        out.append(f"- **{a}** ({text}): " + (", ".join(who) if who else f"⚠ nobody in the {label}"))
    return out


# ---------------------------------------------------------------- markdown

def cell(s):
    return str(s if s not in (None, "") else "-").replace("|", "/").replace("\n", " ")


def link(text, url):
    return f"[{text}]({url})" if url else text


def affil(c):
    return ", ".join(x for x in [c.get("department"), c.get("institution"), c.get("country")] if x)


def works_md(c, k=3):
    out = []
    for w in (c.get("relevant_works") or [])[:k]:
        t = f"{w.get('title')} ({', '.join(str(x) for x in [w.get('venue'), w.get('year')] if x)})"
        out.append(link(t, w.get("url")))
    return out


COI_LABEL = {"none_found": "none found (coverage in 'Method and caveats')", "flagged": "FLAGGED",
             "check": "check", None: "not checked"}


def coi_md(c):
    coi = c.get("coi") or {}
    st = COI_LABEL.get(coi.get("status"), coi.get("status"))
    items = "; ".join(f"{i.get('type')}: {i.get('detail')}" + (f" <{i['url']}>" if i.get("url") else "")
                      for i in coi.get("items") or [] if not str(i.get("type", "")).startswith("opposed"))
    return f"{st}" + (f": {items}" if items else "")


def opposed_md(c):
    return "; ".join(f"{i.get('detail')}" + (f" <{i['url']}>" if i.get("url") else "") for i in opposed_notes(c))


def person_md(c, ctx, heading_prefix=""):
    v = c.get("verification") or {}
    prof = c.get("profiles") or {}
    links = [link("homepage", c.get("homepage"))] if c.get("homepage") else []
    for k, label in (("google_scholar", "Google Scholar"), ("orcid", "ORCID"), ("dblp", "DBLP"), ("openalex", "OpenAlex"),
                     ("linkedin", "LinkedIn")):
        if prof.get(k):
            url = prof[k] if str(prof[k]).startswith("http") else (f"https://orcid.org/{prof[k]}" if k == "orcid" else prof[k])
            links.append(link(label, url))
    rl = c.get("reference_link") or {}
    lines = [f"### {heading_prefix}{c.get('full_name')}: {cell(c.get('position_title'))}, {cell(affil(c))}", ""]
    stage_line = f"- **Career stage:** {STAGE_LABEL.get(c['_stage'], c['_stage'])}"
    if c.get("stage_basis"):
        stage_line += f": {c['stage_basis']}"
    if c.get("_stage_note"):
        stage_line += f" [{c['_stage_note']}]"
    if c.get("position_source"):
        stage_line += f" ({link('source', c['position_source'])}; {check_mark(v.get('position'))})"
    lines.append(stage_line)
    if c.get("email"):
        lines.append(f"- **Email:** {c['email']} ({link('source', c.get('email_source'))}; {check_mark(v.get('email'))})")
    else:
        lines.append("- **Email:** not found on any public page")
    if c.get("phone"):
        lines.append(f"- **Phone:** {c['phone']} ({link('source', c.get('phone_source'))}; {check_mark(v.get('phone'))})")
    else:
        lines.append("- **Phone:** not listed publicly")
    if links:
        lines.append("- **Links:** " + " · ".join(links))
    if rl.get("level") and rl["level"] != "none":
        lines.append(f"- **Reference link:** {REF_LABEL[rl['level']]}" + (f" {rl.get('refs')}" if rl.get("refs") else "")
                     + (f": {rl['detail']}" if rl.get("detail") else ""))
    if ctx["journals"]:
        rec = (c.get("journal_record") or {}).get("journals") or {}
        if rec:
            parts = []
            for j in ctx["journals"]:
                r = rec.get(j["short"]) or {}
                if not r.get("n") and len(ctx["journals"]) > 6:
                    continue                       # many journals: show only the ones this person published in
                ex = "; ".join(link(f"{w.get('title')} ({w.get('year')})", w.get("url")) for w in r.get("works") or [])
                parts.append(f"{j['short']} ({j['mode']}) {r.get('n') or 0}" + (f": {ex}" if ex else ""))
            lines.append(f"- **Papers in the named journals ({ctx['window']}):** "
                         + (" · ".join(parts) if parts else "none"))
        else:
            lines.append("- **Papers in the named journals:** not checked")
    w = works_md(c)
    if w:
        lines.append("- **Relevant work:** " + "; ".join(w))
    f = c.get("fit") or {}
    if f.get("judge"):
        lines.append(f"- **Can judge:** {f['judge']}")
    if ctx["areas"]:
        cv = covers(c)
        lines.append("- **Covers:** " + (", ".join(f"{a} ({t})" for a, t in ctx["areas"] if a in cv) or "none tagged"))
    lines.append(f"- **Fit:** topic {cell(f.get('topic'))} · method {cell(f.get('method'))} · recency "
                 f"{cell(f.get('recency'))} → **{c['_fit']}** · priority **{c['_priority']}**"
                 + (f" (incl. +{c['_jpts']:g} preferred journal)" if c.get("_jpts") else ""))
    if c.get("review_signals"):
        lines.append("- **Reviewing/editorial:** " + "; ".join(c["review_signals"]))
    lines.append(f"- **COI:** {coi_md(c)}")
    if opposed_notes(c):
        lines.append(f"- **⚑ Link to an opposed reviewer:** {opposed_md(c)}")
    if c.get("same_group_as"):
        lines.append("- **Same research group as:** " + ", ".join(c["same_group_as"]) + " (never in the same wave)")
    if c.get("_region_note"):
        lines.append(f"- **Regional balance:** {c['_region_note']}")
    if c.get("notes"):
        lines.append(f"- **Notes:** {c['notes']}")
    if c.get("_warn"):
        lines.append("- **⚠ Check:** " + "; ".join(c["_warn"]))
    lines.append("")
    return lines


def table_md(rows, ctx, wave=False):
    cols = ["Rank" if wave else "#", "Name", "Stage", "Position, affiliation", "Country", "Email", "Phone",
            "Reference link"]
    if ctx["journals"]:
        cols.append("Named journals")
    if ctx["areas"]:
        cols.append("Covers")
    cols += ["Fit", "Priority"]
    out = ["| " + " | ".join(cols) + " |", "|" + "---|" * len(cols)]
    for c in rows:
        rl = c.get("reference_link") or {}
        ref = REF_LABEL[c["_level"]] + (f" {rl.get('refs')}" if rl.get("refs") and c["_level"] in ("lead", "coauthor") else "")
        name = cell(c.get("full_name")) + (" ⚑" if opposed_notes(c) else "")
        vals = [c.get("_rank", "-"), name, STAGE_LABEL.get(c["_stage"]),
                f"{cell(c.get('position_title'))}, {cell(c.get('institution'))}", cc(c) or cell(c.get("country")),
                cell(c.get("email")), cell(c.get("phone")), cell(ref)]
        if ctx["journals"]:
            vals.append(cell(journal_text(c, 2) or ("not checked" if not journal_checked(c) else "none")))
        if ctx["areas"]:
            vals.append(cell(", ".join(covers(c))))
        vals += [c["_fit"], c["_priority"]]
        out.append("| " + " | ".join(str(v) for v in vals) + " |")
    return out


def write_md(path, profile, sec, wave, args, stats, ctx, notes=()):
    title = profile.get("title") or "manuscript"
    ed = (profile.get("editor") or {}).get("name") or "the editor"
    rec = sec["recommended"]
    top = rec[:args.top_n]
    reserve = rec[args.top_n:]
    L = [f"# Reviewer recommendations: {profile.get('manuscript_id') or ''} {title}".replace("  ", " "), "",
         f"Prepared {date.today().isoformat()} for {ed}" + (f" · Journal: {profile['journal']}" if profile.get("journal") else ""),
         "", f"Journal criterion: {journal_criterion(ctx)}  ", f"Regional criterion: {region_criterion(ctx)}",
         "", "> Confidential: personal contact data linked to a manuscript under review. Do not share.", "",
         "## Summary", ""]
    cnt = {}
    for c in top:
        cnt[c["_stage"]] = cnt.get(c["_stage"], 0) + 1
    n_early = sum(v for k, v in cnt.items() if k in EARLY)
    L.append(f"- Recommended: **{len(top)}** of target {args.target}"
             + (f" (+{len(reserve)} reserve)" if reserve else "")
             + f": early-career {n_early} (young faculty {cnt.get('early_faculty', 0)}, postdocs/early researchers "
               f"{cnt.get('early_researcher', 0)}), mid-career {cnt.get('mid', 0)}, senior {cnt.get('senior', 0)}"
             + (f", stage unknown {cnt.get('unknown', 0)}" if cnt.get("unknown") else ""))
    src = {}
    for c in top:
        src[c["_level"]] = src.get(c["_level"], 0) + 1
    L.append(f"- Link to the manuscript's references: lead author of a cited work {src.get('lead', 0)}, coauthor "
             f"{src.get('coauthor', 0)}, cites its key references {src.get('network', 0)}, other {src.get('none', 0)}")
    if ctx["journals"] and len(ctx["journals"]) <= 6:
        parts = []
        for j in ctx["journals"]:
            n = sum(1 for c in top if j["short"] in journal_hits(c))
            parts.append(f"{j['short']} ({j['mode']}) {n}/{len(top)}")
        L.append(f"- Papers in the named journals ({ctx['window']}): " + ", ".join(parts)
                 + (" (required: " + (" and " if ctx["require_all"] else " or ").join(ctx["required"]) + ")"
                    if ctx["required"] else ""))
    elif ctx["journals"]:
        n_any = sum(1 for c in top if journal_hits(c))
        freq = {}
        for c in top:
            for k in journal_hits(c):
                freq[k] = freq.get(k, 0) + 1
        common = ", ".join(f"{k} {v}" for k, v in sorted(freq.items(), key=lambda kv: -kv[1])[:6])
        modes = sorted({j["mode"] for j in ctx["journals"]})
        L.append(f"- Papers in the {len(ctx['journals'])} named journals ({'/'.join(modes)}"
                 + (", any one qualifies" if ctx["required"] and not ctx["require_all"] else "")
                 + f"; {ctx['window']}): {n_any}/{len(top)} recommended have one; most common: {common or '-'}")
    ver = sum(1 for c in top if (c.get("verification") or {}).get("email") in OK_CHECK)
    L.append(f"- Contacts: email {sum(1 for c in top if c.get('email'))}/{len(top)} "
             f"(confirmed on the cited page {ver}), phone {sum(1 for c in top if c.get('phone'))}/{len(top)}")
    L.append(f"- Listed separately: COI-flagged {len(sec['coi'])}, PhD students {len(sec['students'])}, "
             + (f"no required-journal paper {len(sec['journal'])}, " if ctx["required"] else "")
             + f"need contact {len(sec['contact'])}, partial fit {len(sec['backup'])}, excluded {len(sec['excluded'])}")
    L.append(f"- Countries (current institution): top {len(top)}: {dist(top)}; first wave: {dist(wave)}"
             + (f"; authors: {', '.join(ctx['region']['authors_cc'])}" if ctx["region"]["authors_cc"] else ""))
    L.append(f"- Regions: top {len(top)}: {region_dist(top)}")
    n_opp = sum(1 for c in rec if opposed_notes(c))
    if n_opp:
        L.append(f"- ⚑ {n_opp} recommended candidate(s) coauthored with a reviewer the authors opposed (kept, marked ⚑)")
    if len(top) < args.target:
        L.append(f"- **Shortfall:** {args.target - len(top)} below target. See 'Method and caveats' for what to search next.")
    n_warn = sum(1 for c in top if c["_warn"])
    if n_warn:
        L.append(f"- {n_warn} recommended candidate(s) have a ⚠ check item in their details")
    rule = (f"Early-career first, plus {args.anchors} experienced anchor reviewer(s) when available"
            + ("; every core expertise area covered when the pool allows" if ctx["areas"] else "")
            + "; at most one per institution, cited paper and research group"
            + (f"; regional balance: {region_criterion(ctx)}" if ctx["region"]["mode"] != "none" else "") + ".")
    L += ["", f"## Suggested first invitations ({len(wave)})", "", rule, ""]
    if notes:
        L += list(notes) + [""]
    deep = [c for c in wave if c["_rank"] > len(top)]
    if deep:
        names = ", ".join("#%s %s" % (c["_rank"], c.get("full_name") or "") for c in deep)
        L += [f"From the reserve list: {names} "
              "(an experienced anchor or an uncovered expertise area that the main list lacks).", ""]
    L += table_md(wave, ctx, wave=True)
    if ctx["areas"]:
        L += ["", "Expertise coverage of the first wave:", ""] + coverage_lines(wave, ctx["areas"], "first wave")
    L += ["", f"Countries of the first wave: {dist(wave)} ({region_dist(wave)})."]
    L += ["", f"## Ranked recommendations (top {len(top)})", ""]
    L += table_md(top, ctx)
    if ctx["areas"]:
        L += ["", "Core expertise areas: " + "; ".join(f"**{a}** = {t}" for a, t in ctx["areas"]) + "."]
        gaps = [a for a, _ in ctx["areas"] if not any(a in covers(c) for c in top)]
        if gaps:
            L.append(f"⚠ No recommended candidate covers {', '.join(gaps)}: research more people for "
                     f"{'this area' if len(gaps) == 1 else 'these areas'}.")
    if reserve:
        L += ["", "### Reserve (ranked beyond the target)", ""]
        L += table_md(reserve, ctx)
    L += ["", "## Candidate details", ""]
    for c in rec:
        L += person_md(c, ctx, f"{c['_rank']}. ")
    req = (" or ".join(ctx["required"]) if not ctx["require_all"] else " and ".join(ctx["required"]))
    if len(ctx["required"]) > 6:
        req = f"any of the {len(ctx['required'])} required journals"
    for key, title_, note in (
            ("coi", "COI-flagged candidates (not ranked)", "Possible conflict with the authors. Listed with the evidence so "
                                                          "you can decide; invite only if you judge the conflict acceptable."),
            ("students", "PhD students (only if needed)", "Experienced PhD students with relevant first-author work. Many "
                                                          "journals accept them only under their advisor's supervision; "
                                                          "say so in the invitation."),
            ("journal", f"Good fit, but no paper in {req} ({ctx['window']})",
             "These meet every other criterion. Use them if the required-journal pool runs short, or if you relax the "
             "journal requirement."),
            ("contact", "Good fit but no usable email", "Find the address in the journal's reviewer database or the "
                                                        "person's recent papers before inviting."),
            ("backup", "Backups (partial fit)", "Related but less direct expertise.")):
        if sec[key]:
            L += ["", f"## {title_}", "", note, ""]
            for c in sec[key]:
                L += person_md(c, ctx)
    if sec["excluded"]:
        L += ["", "## Excluded", ""]
        for c in sec["excluded"]:
            L.append(f"- {c.get('full_name')}: {c['_excluded']}")
    L += ["", "## Method and caveats", "",
          "- Priority = career-stage points (young faculty 50, postdoc/early researcher 45, mid 25, senior 15, unknown 20) "
          "+ reference-link points (lead author of a cited work 20, coauthor 14, cites the key references 8) "
          + (f"+ {ctx['journal_pts']:g} for a {ctx['window']} paper in a preferred journal "
             f"({', '.join(ctx['preferred'])}) " if ctx["preferred"] else "")
          + "+ 0.30 × fit. Fit = 0.5 topic + 0.3 method + 0.2 recency, rated from each person's published work.",
          f"- Young faculty / early researcher = about {args.young_years} years or less since PhD; the basis is the title "
          "on an official page and the PhD year, never age or name."]
    L.append(f"- Journal criterion: {journal_criterion(ctx)}.")
    L.append(f"- Regional criterion: {region_criterion(ctx)}. Country = the country of the current institution on the "
             "official page cited for the position; it is never inferred from names.")
    if ctx["journals"]:
        jl = ", ".join("%s = %s (%s)" % (j["short"], j["name"], j["mode"]) for j in ctx["journals"])
        L.append(f"- Named journals: {jl}. "
                 f"Papers counted {ctx['window']} from OpenAlex (journal of record). "
                 + (f"Required means the main list only includes people with such a paper in {req}; others are listed "
                    "separately. " if ctx["required"] else "")
                 + ("Preferred journals add priority points; the search still covered people outside them."
                    if ctx["preferred"] else ""))
    L += ["- Emails and phones come only from public pages that show them (linked). None were guessed. "
          "'Verified on page' means an independent re-fetch found the value on the cited page.",
          f"- COI screen: {stats.get('coverage') or 'see each candidate'}. Not finding a conflict in public data does not "
          "prove there is none; invitees should still declare conflicts."]
    if (profile.get("opposed") or []):
        L.append("- Reviewers the authors opposed are excluded, and so are their current lab members and former "
                 "students (from lab pages and CVs). Their other recent coauthors are kept and marked ⚑.")
    L.append("- Before inviting, check the journal system for existing reviewer accounts and current review load.")
    if stats.get("shortfall_hint"):
        L.append(f"- {stats['shortfall_hint']}")
    path.write_text("\n".join(L) + "\n", encoding="utf-8")


# ---------------------------------------------------------------- excel

COLS = [("Rank", 6), ("First wave", 8), ("Priority", 8), ("Name", 24), ("Career stage", 16), ("Position (as listed)", 26),
        ("PhD", 14), ("Department", 26), ("Institution", 28), ("Country", 10), ("Region", 14), ("Email", 28),
        ("Email check", 16),
        ("Phone", 18), ("Phone check", 14), ("Homepage", 30), ("Google Scholar", 30), ("ORCID", 22),
        ("Reference link", 22), ("Cited refs", 10), ("Covers", 8), ("Named-journal papers", 24), ("Fit", 6),
        ("Topic", 6), ("Method", 7), ("Recency", 8), ("Relevant works", 50), ("Can judge", 40),
        ("Reviewing/editorial", 30), ("COI", 40), ("Opposed-reviewer link", 30), ("Notes", 40), ("Check items", 30),
        ("Email source", 30), ("Phone source", 30), ("Position source", 30), ("Checked", 11)]


def row_of(c):
    v = c.get("verification") or {}
    p = c.get("profiles") or {}
    f = c.get("fit") or {}
    rl = c.get("reference_link") or {}
    phd = " ".join(str(x) for x in [c.get("phd_year"), c.get("phd_institution")] if x)
    works = "\n".join(f"{w.get('title')} ({w.get('venue') or ''} {w.get('year') or ''}) {w.get('url') or ''}".strip()
                      for w in (c.get("relevant_works") or [])[:3])
    orcid = p.get("orcid")
    if orcid and not str(orcid).startswith("http"):
        orcid = f"https://orcid.org/{orcid}"
    jt = journal_text(c) or ("" if not c.get("journal_record") else ("none" if journal_checked(c) else "not checked"))
    return [c.get("_rank"), "yes" if c.get("_wave") else "", c["_priority"], c.get("full_name"),
            STAGE_LABEL.get(c["_stage"]), c.get("position_title"), phd, c.get("department"), c.get("institution"),
            c.get("country"), region_name(cc(c)) if cc(c) else "", c.get("email"),
            check_mark(v.get("email")) if c.get("email") else "",
            c.get("phone"), check_mark(v.get("phone")) if c.get("phone") else "", c.get("homepage"),
            p.get("google_scholar"), orcid, REF_LABEL.get(c["_level"]),
            ", ".join(str(x) for x in rl.get("refs") or []), ", ".join(covers(c)), jt, c["_fit"], f.get("topic"),
            f.get("method"), f.get("recency"), works, f.get("judge"), "; ".join(c.get("review_signals") or []),
            coi_md(c) if not c.get("_excluded") else c["_excluded"], opposed_md(c), c.get("notes"),
            "; ".join((c.get("_warn") or []) + ([c["_region_note"]] if c.get("_region_note") else [])),
            c.get("email_source"), c.get("phone_source"), c.get("position_source"),
            c.get("checked_at")]


def write_xlsx(path, sec, ref_authors, profile, args, ctx):
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Font, PatternFill
        from openpyxl.utils import get_column_letter
    except ImportError:
        import csv
        with open(path.with_suffix(".csv"), "w", newline="", encoding="utf-8-sig") as fh:
            wr = csv.writer(fh)
            wr.writerow([c for c, _ in COLS])
            for c in sec["recommended"]:
                wr.writerow([("'" + str(x)) if isinstance(x, str) and x[:1] != "" and x[:1] in "=+-@" else x for x in row_of(c)])
        print("openpyxl not installed: wrote CSV instead")
        return
    wb = Workbook()
    hdr_font, hdr_fill = Font(bold=True, color="FFFFFF"), PatternFill("solid", fgColor="1F4E78")
    wave_fill, early_fill = PatternFill("solid", fgColor="E2EFDA"), PatternFill("solid", fgColor="F2F8EE")
    url_cols = {"Homepage", "Google Scholar", "ORCID", "Email source", "Phone source", "Position source"}

    def sheet(ws, rows):
        ws.append([c for c, _ in COLS])
        for i, (name, width) in enumerate(COLS, 1):
            ws.column_dimensions[get_column_letter(i)].width = width
            ws.cell(1, i).font, ws.cell(1, i).fill = hdr_font, hdr_fill
            ws.cell(1, i).alignment = Alignment(wrap_text=True, vertical="center")
        for c in rows:
            vals = [("'" + x) if isinstance(x, str) and x[:1] != "" and x[:1] in "=+-@" else x for x in row_of(c)]
            ws.append(vals)
            r = ws.max_row
            for i, (name, _) in enumerate(COLS, 1):
                cl = ws.cell(r, i)
                cl.alignment = Alignment(wrap_text=True, vertical="top")
                val = cl.value
                if name in url_cols and isinstance(val, str) and val.startswith("http"):
                    cl.hyperlink, cl.font = val, Font(color="0563C1", underline="single")
                if name == "Email" and val:
                    cl.hyperlink, cl.font = f"mailto:{val}", Font(color="0563C1", underline="single")
                if c.get("_wave"):
                    cl.fill = wave_fill
                elif c["_stage"] in EARLY:
                    cl.fill = early_fill
        ws.freeze_panes = "E2"
        ws.auto_filter.ref = ws.dimensions

    ws = wb.active
    ws.title = "Recommended"
    sheet(ws, sec["recommended"])
    for key, name in (("coi", "COI-flagged"), ("students", "PhD students"), ("journal", "No required-journal paper"),
                      ("contact", "Needs contact"), ("backup", "Backups"), ("excluded", "Excluded")):
        if sec[key]:
            sheet(wb.create_sheet(name), sec[key])
    if ref_authors:
        ws = wb.create_sheet("Reference authors")
        heads = [("Name", 26), ("Cited refs", 18), ("# refs", 7), ("First-author", 9), ("Last-author", 9),
                 ("Latest cited year", 10), ("Current institution (OpenAlex)", 36), ("Earliest affiliation year", 10),
                 ("Works", 8), ("Manuscript author?", 10), ("OpenAlex", 30)]
        ws.append([h for h, _ in heads])
        for i, (h, wdt) in enumerate(heads, 1):
            ws.column_dimensions[get_column_letter(i)].width = wdt
            ws.cell(1, i).font, ws.cell(1, i).fill = hdr_font, hdr_fill
        for p in ref_authors[:150]:
            pr = p.get("profile") or {}
            ws.append([p["name"], ", ".join(map(str, p["cited_refs"])), p["n_refs"], p["n_first"], p["n_last"],
                       p.get("latest_ref_year"), pr.get("current_institution"), pr.get("first_year_proxy"),
                       pr.get("works_count"), "yes" if p.get("is_manuscript_author") else "",
                       pr.get("openalex_url")])
        ws.freeze_panes = "B2"
        ws.auto_filter.ref = ws.dimensions
    ws = wb.create_sheet("Method")
    lines = [f"Prepared {date.today().isoformat()}", f"Manuscript: {profile.get('manuscript_id') or ''} {profile.get('title') or ''}",
             "Priority = stage points + reference points" + (" + preferred-journal points" if ctx["preferred"] else "")
             + " + 0.30 x fit",
             "Stage points: young faculty 50, postdoc/early researcher 45, mid 25, senior 15, unknown 20",
             "Reference points: lead author of cited work 20, coauthor of cited work 14, cites key refs 8, none 0",
             "Fit = 0.5 topic + 0.3 method + 0.2 recency (0-100 each)",
             f"Early career = about {args.young_years} years or less since PhD (title on official page + PhD year)",
             f"Journal criterion: {journal_criterion(ctx)}",
             f"Regional criterion: {region_criterion(ctx)} (country of the current institution, never inferred from names)"]
    if ctx["areas"]:
        lines.append("Core expertise areas (Covers column): " + "; ".join(f"{a} = {t}" for a, t in ctx["areas"]))
    if ctx["journals"]:
        lines.append(f"Named journals ({ctx['window']}): " + "; ".join(f"{j['short']} = {j['name']} ({j['mode']})"
                                                                       for j in ctx["journals"])
                     + (f"; preferred-journal points {ctx['journal_pts']:g}" if ctx["preferred"] else ""))
    lines += ["Green rows = suggested first invitations; light green = early-career",
              "Opposed-reviewer link = coauthored with a reviewer the authors opposed (kept, flagged)",
              "Emails/phones were copied from the linked public pages, never guessed.",
              "Confidential: personal contact data linked to a manuscript under review."]
    for line in lines:
        ws.append([line])
    ws.column_dimensions["A"].width = 110
    wb.save(path)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("work_dir")
    ap.add_argument("--out", required=True)
    ap.add_argument("--target", type=int, default=None)
    ap.add_argument("--first-wave", type=int, default=5)
    ap.add_argument("--anchors", type=int, default=1, help="mid/senior experts in the first wave (0 = early-career only)")
    ap.add_argument("--fit-min", type=float, default=50)
    ap.add_argument("--young-years", type=int, default=None)
    args = ap.parse_args()
    work, out = Path(args.work_dir), Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    profile = load_json(work / "manuscript_profile.json", {}) or {}
    settings = profile.get("settings") or {}
    args.target = args.target or int(settings.get("target") or 15)
    args.young_years = args.young_years or int(settings.get("young_years") or 10)
    ctx = make_ctx(profile)
    ctx["young"] = args.young_years
    cands = load_json(work / "candidates.json")
    if not cands:
        sys.exit("no candidates.json (or it is empty)")
    ids = [c.get("id") for c in cands]
    dup = {i for i in ids if ids.count(i) > 1}
    if dup:
        sys.exit(f"duplicate candidate ids: {sorted(dup)}")

    sec = assign(cands, args.fit_min, args.young_years, ctx)
    sec["recommended"], list_notes, args.top_n = list_balance(sec["recommended"], args.target, ctx["region"],
                                                              args.first_wave)
    everyone = [c for c in cands if not c.get("_excluded")]
    wave, wave_notes = first_wave(sec["recommended"], args.first_wave, args.anchors, args.top_n, ctx["areas"],
                                  ctx["region"], everyone)
    notes = list_notes + wave_notes
    coverage = next(((c.get("coi") or {}).get("coverage") for c in cands if (c.get("coi") or {}).get("coverage")), None)
    stats = {"coverage": coverage}
    if min(len(sec["recommended"]), args.top_n) < args.target:
        stats["shortfall_hint"] = ("Shortfall: search the citation network more widely (more key references, earlier "
                                   "years), recent issues of the target journal, and workshop/special-session organizers "
                                   "in the field; then re-run."
                                   + (" With a required journal: run journal_authors.py find with more pages or an "
                                      "earlier --since, or list the people in 'no required-journal paper' for the editor."
                                      if ctx["required"] else ""))
    write_md(out / "reviewer_recommendations.md", profile, sec, wave, args, stats, ctx, notes)
    write_xlsx(out / "reviewer_recommendations.xlsx", sec, load_json(work / "reference_authors.json", []), profile, args,
               ctx)

    top = sec["recommended"][:args.top_n]
    print(f"recommended {len(sec['recommended'])} (shown as top {len(top)}), COI-flagged {len(sec['coi'])}, "
          f"students {len(sec['students'])}, "
          + (f"no required-journal paper {len(sec['journal'])}, " if ctx["required"] else "")
          + f"need contact {len(sec['contact'])}, backups {len(sec['backup'])}, excluded {len(sec['excluded'])}")
    print("first wave: " + "; ".join(f"#{c['_rank']} {c.get('full_name')} ({STAGE_LABEL[c['_stage']]}"
                                      + (f", covers {','.join(covers(c))}" if ctx["areas"] else "") + ")" for c in wave))
    if ctx["areas"]:
        unc = [a for a, _ in ctx["areas"] if not any(a in covers(c) for c in wave)]
        if unc:
            print(f"  ⚠ first wave does not cover {', '.join(unc)} (no eligible recommended candidate covers it)")
    print(f"countries: top {len(top)}: {dist(top)}; first wave: {dist(wave)}")
    print(f"journal criterion: {journal_criterion(ctx)}\nregional criterion: {region_criterion(ctx)}")
    for n_ in notes:
        print(f"  {n_}")
    if not ctx["journals"] and not ctx["prefs"].get("journals"):
        print("  ⚠ no journal preference recorded: ask the editor (Step 1) or set preferences.journals")
    if not ctx["prefs"].get("region") and ctx["region"]["mode"] == "none":
        print("  ⚠ no regional preference recorded: ask the editor (Step 1) or set preferences.region")
    for c in top:
        print(f"  {c['_rank']:>2}. {c['_priority']:5.1f}  {c.get('full_name', '')[:26]:26} {cc(c) or '?':2} "
              f"{STAGE_LABEL[c['_stage']]:27} "
              f"{REF_LABEL[c['_level']][:26]:26} fit {c['_fit']:>3}"
              + (f" {','.join(covers(c)):5}" if ctx["areas"] else "")
              + (f" {journal_text(c)[:22]:22}" if ctx["journals"] else "")
              + f"  {(c.get('institution') or '')[:30]}" + (" ⚑" if opposed_notes(c) else ""))
    warn = [(c.get("id"), c.get("full_name"), c["_warn"]) for c in cands if c.get("_warn") and not c.get("_excluded")]
    if warn:
        print("\ncheck items:")
        for cid, name, w in warn:
            print(f"  {cid} {name}: {'; '.join(w)}")
    print(f"\nwrote {out / 'reviewer_recommendations.md'}\nwrote {out / 'reviewer_recommendations.xlsx'}")


if __name__ == "__main__":
    main()
