#!/usr/bin/env python3
"""Journals the editor named: find people who publish there on this topic, and check who on the long-list does.

usage: python3 -I journal_authors.py <work_dir> target --mode required|preferred [--issn 1598-6446]
       python3 -I journal_authors.py <work_dir> refs  --mode required|preferred
       python3 -I journal_authors.py <work_dir> find  [--since 2021] [--terms "a" "b" ...] [--query "..."] [--add]
                                                       [--pages 1] [--country KR,EUR]
       python3 -I journal_authors.py <work_dir> check [--since 2021]

target adds the manuscript's own journal (manuscript_profile.json "journal", or manuscript_meta.json "journal_guess"
       from the cover page) to journals[] with the given mode. Give --issn when you know it: a lookup by name costs 10
       credits and can pick a similarly named journal.
refs   sets journals[] to every journal the manuscript cites ("people who published in the journals in the reference
       list"); conference proceedings, books and preprint servers are left out. Cost: 1 credit per 50 references.
find --country  keeps only works with an author at an institution in those countries (ISO codes or region keys such as
       EUR, NAM) and only those authors: the regional-balance search when the journal pool comes from one country.

reads   <work>/manuscript_profile.json   journals[] {name, short, issn, mode: required|preferred, source_id},
                                         key_refs, search_terms, authors, editor, settings.journal_years (default 5)
        <work>/references_resolved.json  (find: OpenAlex ids of the key references)
        <work>/longlist.json, <work>/candidates.json   (check)
writes  find:  <work>/journal_authors.json   authors of recent papers in the named journals that cite a key reference
                                             or match the field terms, with their papers there
               <work>/manuscript_profile.json   journals[].source_id / oa_name filled in
        check: journal_record on every long-list and candidate entry that has an OpenAlex id:
               {"source": "auto", "window": "2021-2026", "journals": {"IJCAS": {"n": 2, "latest": 2024, "works": [...]}}}

Cost (OpenAlex credits): journal by ISSN 0 (by name 10); find queries all named journals at once (up to 50 per
query): citing key refs 1 per page, field-term search 10 per page; check 1 per page of 200 works per 50 people.
A typical run: 15-35 credits, whatever the number of journals.
Only the journal, IDs of published works and generic field terms (profile search_terms) go out, never manuscript text.
"""

import argparse
import re
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (THIS_YEAR, Http, RateLimited, load_json, name_key, names_match, oa_short,  # noqa: E402
                    openalex_country_filter, same_institution, save_json)

WORK_SELECT = "id,doi,display_name,publication_year,authorships,primary_location"


def journals_of(profile):
    out = []
    for j in profile.get("journals") or []:
        if isinstance(j, str):
            j = {"name": j}
        j.setdefault("short", j.get("name"))
        j.setdefault("mode", "preferred")
        out.append(j)
    return out


def resolve_journals(http, profile):
    js = journals_of(profile)
    for j in js:
        if j.get("source_id"):
            continue
        src = None
        for issn in [j.get("issn")] if isinstance(j.get("issn"), str) else (j.get("issn") or []):
            src = http.openalex(f"sources/issn:{issn}", select="id,display_name,issn,works_count")
            if src:
                break
        if not src and j.get("name"):
            res = http.openalex("sources", search=j["name"], select="id,display_name,issn,works_count", **{"per-page": 3})
            hits = (res or {}).get("results") or []
            src = hits[0] if hits else None
            if src:
                print(f"  ! {j['name']}: matched by name to '{src['display_name']}' (ISSN {src.get('issn')}); "
                      "confirm it, or give the ISSN", file=sys.stderr)
        if src:
            j["source_id"] = oa_short(src["id"])
            j["oa_name"] = src.get("display_name")
            j["issn"] = src.get("issn") or j.get("issn")
        else:
            print(f"  ! journal not found in OpenAlex: {j.get('name')}", file=sys.stderr)
    profile["journals"] = js
    return [j for j in js if j.get("source_id")]


def works(http, filt, search=None, pages=1, info=None):
    """Up to `pages` x 200 works; `info["count"]` gets the total that matched, so callers can tell a cut-off list.
    Uses page numbers, not cursor paging: anonymous cursor paging past page 1 is refused (HTTP 401), and page numbers
    reach 10,000 results, far more than any query here needs."""
    out, count = [], 0
    for page in range(1, min(pages, 50) + 1):
        params = {"filter": filt, "select": WORK_SELECT, "page": page, "per-page": 200}
        if search:
            params["search"] = search
        data = http.openalex("works", **params)
        if not data:
            if page > 1:
                print(f"  warning: page {page} of a works query failed; {len(out)} of {count} results kept")
            break
        res = data.get("results") or []
        out += res
        count = (data.get("meta") or {}).get("count") or 0
        if len(res) < 200 or len(out) >= count:
            break
    if info is not None:
        info["count"] = count
    return out


def work_brief(w, short):
    return {"title": w.get("display_name"), "year": w.get("publication_year"), "journal": short,
            "url": w.get("doi") or w.get("id")}


def short_name(name):
    """Readable short label for a journal: 'IEEE Transactions on Robotics' -> 'IEEE T Robotics' style is unclear, so
    keep the name but drop filler words; the report shows only journals a person actually published in."""
    words = [w for w in re.split(r"\s+", name or "") if w.lower() not in ("the", "of", "and", "&", "on", "for", "in")]
    out = " ".join(words)
    return out if len(out) <= 48 else out[:46] + "…"


def from_refs(args, http, profile, work):
    res = load_json(work / "references_resolved.json", {}) or {}
    ids = [oa_short(r["oa_id"]) for r in res.get("references") or [] if r.get("oa_id")]
    srcs, n_refs = {}, {}
    try:
        for i in range(0, len(ids), 50):
            data = http.openalex("works", filter="openalex:" + "|".join(ids[i:i + 50]), select="id,primary_location",
                                 **{"per-page": 50})
            for w in (data or {}).get("results") or []:
                src = (w.get("primary_location") or {}).get("source") or {}
                if src.get("id") and src.get("type") == "journal":
                    sid = oa_short(src["id"])
                    srcs[sid] = src
                    n_refs[sid] = n_refs.get(sid, 0) + 1
    except RateLimited as ex:
        sys.exit(f"STOPPED: {ex}")
    keep = {j.get("source_id"): j for j in journals_of(profile) if j.get("source_id")}
    out = []
    for sid, src in sorted(srcs.items(), key=lambda kv: -n_refs[kv[0]]):
        j = keep.get(sid) or {"name": src.get("display_name"), "short": short_name(src.get("display_name")),
                              "source_id": sid, "oa_name": src.get("display_name"), "issn": src.get("issn_l")}
        j["mode"] = args.mode
        j["cited_refs"] = n_refs[sid]
        out.append(j)
    profile["journals"] = out + [j for j in journals_of(profile) if j.get("source_id") not in srcs]
    profile.setdefault("journals_note", f"journals cited in the reference list ({args.mode}, any one qualifies)")
    save_json(work / "manuscript_profile.json", profile)
    unresolved = [r["n"] for r in res.get("references") or [] if not r.get("oa_id") and not r.get("unpublished")]
    print(f"{len(out)} journals in the reference list (from {len(ids)} resolved references), mode {args.mode}:")
    for j in out:
        print(f"  {j['cited_refs']:>2} refs  {j['source_id']:12} {j['oa_name']}")
    if unresolved:
        print(f"unresolved references (check their venue by hand and add journals if missing): {unresolved}")
    print(http.summary())


def add_target(args, http, profile, work):
    meta = load_json(work / "manuscript_meta.json", {}) or {}
    name = profile.get("journal") or meta.get("journal_guess")
    if not name:
        sys.exit("no target journal: set manuscript_profile.json \"journal\" first")
    profile["journal"] = name
    js = journals_of(profile)
    hit = next((j for j in js if (j.get("name") or "").lower() == name.lower() or j.get("target")), None)
    if not hit:
        hit = {"name": name, "short": profile.get("journal_short") or (meta.get("cited_in_journal") or {}).get("journal")
               or name, "target": True}
        if args.issn:
            hit["issn"] = args.issn
        js.append(hit)
    hit["mode"], hit["target"] = args.jmode, True
    profile["journals"] = js
    try:
        resolve_journals(http, profile)
    except RateLimited as ex:
        sys.exit(f"STOPPED: {ex}")
    save_json(work / "manuscript_profile.json", profile)
    print(f"target journal {name} added as {args.jmode}: OpenAlex source {hit.get('source_id') or 'NOT FOUND'} "
          f"({hit.get('oa_name') or '-'}; ISSN {hit.get('issn') or '-'})")
    print(http.summary())


def find(args, http, profile, work):
    js = resolve_journals(http, profile)
    save_json(work / "manuscript_profile.json", profile)
    if not js:
        sys.exit("no journal could be resolved; add an ISSN to manuscript_profile.json journals[]")
    since = args.since
    res = load_json(work / "references_resolved.json", {}) or {}
    by_n = {r["n"]: r for r in res.get("references") or []}
    key_ids = [oa_short(by_n[n]["oa_id"]) for n in profile.get("key_refs") or [] if (by_n.get(n) or {}).get("oa_id")]
    terms = args.terms or (profile.get("search_terms") or [])[:8]
    search = args.query or (" OR ".join(f'"{t}"' if " " in t else t for t in terms) if terms else None)

    ms_ids = {oa_short(i) for a in profile.get("authors") or []
              for i in (a.get("oa_ids") or []) + ([a["oa_id"]] if a.get("oa_id") else []) if i}
    ms_names = [a.get("name") for a in profile.get("authors") or [] if a.get("name")]
    editor = ((profile.get("editor") or {}).get("name") or "").strip()
    # people already ruled out: opposed, declined, and anyone in research/excluded.json or marked excluded
    gone = [o if isinstance(o, dict) else {"name": o} for o in profile.get("opposed") or []]
    gone += [x for x in profile.get("already_contacted") or [] if isinstance(x, dict) and x.get("status") == "declined"]
    gone += [{"name": e.get("full_name") or e.get("name"), "oa_id": e.get("oa_id")}
             for f in ("research/excluded.json", "candidates.json") for e in load_json(work / f, []) or []
             if f.endswith("excluded.json") or e.get("excluded")]
    gone_ids = {oa_short(i) for g in gone for i in (g.get("oa_ids") or []) + [g.get("oa_id")] if i}
    gone_names = [g.get("name") for g in gone if g.get("name")]
    ref_ids = {p["oa_id"] for p in load_json(work / "reference_authors.json", []) or [] if p.get("oa_id")}
    net_ids = {p["oa_id"] for p in load_json(work / "network_authors.json", []) or [] if p.get("oa_id")}

    people, n_found = {}, {}
    prev = (load_json(work / "journal_authors.json", {}) or {}) if args.add else {}
    for p in prev.get("authors") or []:          # --add: merge with an earlier find (e.g. one query per core area)
        people[p["oa_id"]] = p
    short_of = {j["source_id"]: j["short"] for j in js}
    countries = openalex_country_filter([x for x in (args.country or "").split(",") if x.strip()])
    if args.country and not countries:
        sys.exit(f"--country {args.country}: no known country code or region key")
    cset = set(countries.split("|")) if countries else None
    try:
        for i in range(0, len(js), 50):
            group = js[i:i + 50]
            base = (f"primary_location.source.id:{'|'.join(j['source_id'] for j in group)},"
                    f"publication_year:>{since - 1}"
                    + (f",authorships.institutions.country_code:{countries}" if countries else ""))
            ws = {}
            if key_ids:
                for w in works(http, base + ",cites:" + "|".join(key_ids[:50]), pages=args.pages):
                    ws.setdefault(w["id"], [w, set()])[1].add("cites key refs")
            if search:
                for w in works(http, base, search=search, pages=args.pages):
                    ws.setdefault(w["id"], [w, set()])[1].add("field terms")
            for w, why in ws.values():
                short = short_of.get(oa_short(((w.get("primary_location") or {}).get("source") or {}).get("id")))
                if not short:
                    continue
                n_found[short] = n_found.get(short, 0) + 1
                n_auth = len(w.get("authorships") or [])
                for k, au in enumerate(w.get("authorships") or []):
                    aid = oa_short((au.get("author") or {}).get("id"))
                    name = (au.get("author") or {}).get("display_name")
                    if not aid or aid in ms_ids or any(names_match(name or "", m) for m in ms_names):
                        continue
                    if editor and names_match(name or "", editor):
                        continue
                    if aid in gone_ids or any(names_match(name or "", g) for g in gone_names):
                        continue
                    a_cc = {x.get("country_code") for x in au.get("institutions") or [] if x.get("country_code")}
                    if cset is not None and not (a_cc & cset):
                        continue                  # coauthor from elsewhere on a work the country filter found
                    p = people.setdefault(aid, {"name": name, "oa_id": aid, "journals": {}, "works": [], "n_first": 0,
                                                "n_last": 0, "cites_key": 0, "institutions": [], "latest_year": 0,
                                                "in_references": aid in ref_ids, "in_network": aid in net_ids})
                    wb = {**work_brief(w, short), "why": sorted(why)}
                    old = next((x for x in p["works"] if x["url"] == wb["url"]), None)
                    if old:
                        old["why"] = sorted(set(old["why"]) | set(wb["why"]))
                        continue
                    p["journals"][short] = p["journals"].get(short, 0) + 1
                    p["works"].append(wb)
                    p["n_first"] += k == 0
                    p["n_last"] += k == n_auth - 1 and n_auth > 1
                    p["cites_key"] += "cites key refs" in why
                    yr = w.get("publication_year") or 0
                    if yr >= p["latest_year"]:
                        p["latest_year"] = yr
                        insts = [i.get("display_name") for i in au.get("institutions") or [] if i.get("display_name")]
                        if insts:
                            p["institutions"] = insts
                            p["countries"] = sorted(a_cc)
    except RateLimited as ex:
        print(f"STOPPED early: {ex}")
    summary = [f"{k}: {v}" for k, v in sorted(n_found.items(), key=lambda kv: -kv[1])]
    print(f"matching papers since {since} by journal: " + ("; ".join(summary) or "none"))
    ranked = sorted(people.values(), key=lambda p: (-(p["cites_key"] > 0), -len(p["works"]),
                                                     -(p["n_first"] + p["n_last"]), -p["latest_year"]))
    queries = (prev.get("queries") or []) + [search + (f" [countries {countries}]" if countries else "")
                                             if search else (f"[cites key refs; countries {countries}]" if countries
                                                             else None)]
    save_json(work / "journal_authors.json", {"since": since, "queries": queries, "key_refs": profile.get("key_refs"),
                                              "journals": [{k: j.get(k) for k in ("name", "short", "mode", "source_id",
                                                                                  "oa_name", "issn")} for j in js],
                                              "authors": ranked})
    print(f"{len(ranked)} authors (manuscript authors, editor, opposed/declined and excluded people removed). Top 40:")
    for p in ranked[:40]:
        tag = "ref" if p["in_references"] else ("net" if p["in_network"] else "")
        print(f"  {p['name'][:26]:26} {p['oa_id']:12} papers {len(p['works'])} (first {p['n_first']}, last "
              f"{p['n_last']}, cite key {p['cites_key']}) {','.join(f'{k}:{v}' for k, v in p['journals'].items()):14} "
              f"{p['latest_year']} {tag:3} {','.join(p.get('countries') or [])[:5]:3} "
              f"{(p['institutions'] or [''])[0][:34]}")
    print(http.summary())


def check(args, http, profile, work):
    js = resolve_journals(http, profile)
    save_json(work / "manuscript_profile.json", profile)
    if not js:
        sys.exit("no journal could be resolved; add an ISSN to manuscript_profile.json journals[]")
    since = args.since
    files = {"longlist.json": load_json(work / "longlist.json"), "candidates.json": load_json(work / "candidates.json")}
    entries = [e for f in files.values() if f for e in f if not e.get("excluded")]
    for e in entries:                       # missing OpenAlex id: ORCID and DOI lookups are free
        orcid = str(((e.get("profiles") or {}).get("orcid")) or e.get("orcid") or "").rstrip("/").split("/")[-1]
        if not e.get("oa_id") and len(orcid) == 19:
            try:
                a = http.openalex(f"authors/orcid:{orcid}", select="id,display_name")
            except RateLimited:
                a = None
            if a and names_match(a.get("display_name") or "", e.get("full_name") or e.get("name") or ""):
                e["oa_id"] = oa_short(a["id"])
                print(f"  OpenAlex id from ORCID: {e.get('full_name') or e.get('name')} -> {e['oa_id']}")
        if not e.get("oa_id"):              # or from the DOI of one of their own listed works (also free)
            for w in e.get("relevant_works") or []:
                m = re.search(r"10\.\d{4,9}/[^\s\"<>]+", str(w.get("url") or w.get("doi") or ""))
                if not m:
                    continue
                try:
                    data = http.openalex(f"works/doi:{m.group(0).rstrip('.')}", select="id,authorships")
                except RateLimited:
                    data = None
                hit = [au for au in (data or {}).get("authorships") or []
                       if names_match((au.get("author") or {}).get("display_name") or "",
                                      e.get("full_name") or e.get("name") or "")]
                if len(hit) == 1 and (hit[0].get("author") or {}).get("id"):
                    e["oa_id"] = oa_short(hit[0]["author"]["id"])
                    print(f"  OpenAlex id from a listed work's DOI: {e.get('full_name') or e.get('name')} -> {e['oa_id']}")
                    break
    # OpenAlex sometimes splits one person into several author ids: also use ids that the journal search found for the
    # same name at the same institution
    found = (load_json(work / "journal_authors.json", {}) or {}).get("authors") or []

    def ids_of(e):
        out = {oa_short(e["oa_id"])} if e.get("oa_id") else set()
        nm, inst = e.get("full_name") or e.get("name") or "", e.get("institution") or e.get("institution_hint")
        for p in found:
            if inst and names_match(p["name"], nm) and any(same_institution(inst, i) for i in p.get("institutions") or []):
                out.add(p["oa_id"])
        return out
    for e in entries:
        extra = ids_of(e) - ({oa_short(e["oa_id"])} if e.get("oa_id") else set())
        if extra and e.get("oa_id"):
            e["oa_ids_alt"] = sorted(extra)
            print(f"  also using split OpenAlex profile(s) {sorted(extra)} for {e.get('full_name') or e.get('name')}")
    ids = sorted({i for e in entries for i in ids_of(e)})
    src = "|".join(j["source_id"] for j in js)
    short_of = {j["source_id"]: j["short"] for j in js}
    rec = {}
    stopped = None
    def fetch_all(chunk):
        """All matching works for these authors. If the list is cut off at 2000 (a prolific author, or an OpenAlex
        profile that merges many namesakes), split the authors and query each half."""
        filt = (f"authorships.author.id:{'|'.join(chunk)},primary_location.source.id:{src},"
                f"publication_year:>{since - 1}")
        info = {}
        got = works(http, filt, pages=10, info=info)
        if len(got) >= info.get("count", 0) or len(chunk) == 1:
            if len(got) < info.get("count", 0):
                print(f"  warning: {chunk[0]} has {info['count']} works in the named journals; counted the first "
                      f"{len(got)} (likely a merged OpenAlex profile)")
            return got
        print(f"  {info['count']} works for {len(chunk)} authors exceed one query; splitting")
        half = len(chunk) // 2
        return fetch_all(chunk[:half]) + fetch_all(chunk[half:])

    try:
        for i in range(0, len(ids), 50):
            chunk = ids[i:i + 50]
            seen = set()
            for w in fetch_all(chunk):
                if w.get("id") in seen:
                    continue
                seen.add(w.get("id"))
                short = short_of.get(oa_short(((w.get("primary_location") or {}).get("source") or {}).get("id")))
                if not short:
                    continue
                for au in w.get("authorships") or []:
                    aid = oa_short((au.get("author") or {}).get("id"))
                    if aid in chunk:
                        r = rec.setdefault(aid, {}).setdefault(short, {"n": 0, "latest": 0, "works": []})
                        r["n"] += 1
                        r["latest"] = max(r["latest"], w.get("publication_year") or 0)
                        if len(r["works"]) < 3:
                            r["works"].append(work_brief(w, short))
    except RateLimited as ex:
        stopped = str(ex)
    window = f"{since}-{THIS_YEAR}"
    for e in entries:
        aid = oa_short(e.get("oa_id"))
        if aid and not stopped:
            got = {}
            for i in ids_of(e):
                for short, r in rec.get(i, {}).items():
                    g = got.setdefault(short, {"n": 0, "latest": 0, "works": []})
                    g["n"] += r["n"]
                    g["latest"] = max(g["latest"], r["latest"])
                    g["works"] = (g["works"] + r["works"])[:3]
            e["journal_record"] = {"source": "auto", "window": window, "checked_at": date.today().isoformat(),
                                   "journals": {j["short"]: got.get(j["short"], {"n": 0, "latest": None, "works": []})
                                                for j in js}}
        elif not aid and (e.get("journal_record") or {}).get("source") != "agent":
            e["journal_record"] = {"source": None, "note": "not checked: no OpenAlex id"}
    for name, data in files.items():
        if data is not None:
            save_json(work / name, data)
    people = {}                             # one line per person, though they may be on both lists
    for e in sorted(entries, key=lambda e: not e.get("oa_id")):
        people.setdefault(name_key(e.get("full_name") or e.get("name") or ""), e)
    def has(e, short):
        return (((e.get("journal_record") or {}).get("journals") or {}).get(short) or {}).get("n")
    counts = [(j, sum(1 for e in people.values() if has(e, j["short"]))) for j in js]
    if len(js) > 6:
        n_any = sum(1 for e in people.values() if any(has(e, j["short"]) for j in js))
        print(f"{n_any} of {len(people)} people (long-list and candidates) have a paper in at least one of the "
              f"{len(js)} journals in {window}; by journal: "
              + ", ".join(f"{j['short']} {n}" for j, n in sorted(counts, key=lambda x: -x[1]) if n))
    else:
        for j, n in counts:
            print(f"{j['short']} ({j['mode']}): {n} of {len(people)} people (long-list and candidates) have a paper "
                  f"there in {window}")
    nochk = sorted({e.get("full_name") or e.get("name") for e in people.values() if not e.get("oa_id")})
    if nochk:
        print(f"not checked (no OpenAlex id; research agents can fill journal_record by hand): {', '.join(nochk[:15])}")
    if stopped:
        print(f"STOPPED early: {stopped}")
    print(http.summary())


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("work_dir")
    ap.add_argument("mode", choices=["target", "refs", "find", "check"])
    ap.add_argument("--mode", dest="jmode", choices=["required", "preferred"], default=None,
                    help="target/refs: how strictly the journals apply (ask the editor)")
    ap.add_argument("--issn", default=None, help="target: the journal's ISSN (saves a 10-credit name search)")
    ap.add_argument("--country", default=None, help="find: ISO country codes or region keys, comma-separated")
    ap.add_argument("--since", type=int, default=None, help="first publication year counted (default: journal_years)")
    ap.add_argument("--terms", nargs="*", default=None, help="field terms for the search (default: profile search_terms)")
    ap.add_argument("--pages", type=int, default=1, help="pages of 200 works per query (find)")
    ap.add_argument("--query", default=None, help="find: a full OpenAlex search expression (AND/OR/quotes) built from "
                                                  "generic field terms, instead of --terms")
    ap.add_argument("--add", action="store_true", help="find: merge into the existing journal_authors.json")
    args = ap.parse_args()
    work = Path(args.work_dir)
    profile = load_json(work / "manuscript_profile.json")
    if not profile:
        sys.exit("need manuscript_profile.json")
    if args.mode == "target":
        if not args.jmode:
            sys.exit("target needs --mode required|preferred (ask the editor)")
        add_target(args, Http(work), profile, work)
        return
    if args.mode == "refs":
        if not args.jmode:
            sys.exit("refs needs --mode required|preferred (ask the editor)")
        args.mode = args.jmode
        from_refs(args, Http(work), profile, work)
        return
    if not journals_of(profile):
        sys.exit("manuscript_profile.json has no journals[]: nothing to do")
    yrs = int((profile.get("settings") or {}).get("journal_years") or 5)
    args.since = args.since or THIS_YEAR - yrs
    http = Http(work)
    (find if args.mode == "find" else check)(args, http, profile, work)


if __name__ == "__main__":
    main()
