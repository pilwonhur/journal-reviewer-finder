#!/usr/bin/env python3
"""Resolve the manuscript's references to published works and aggregate their authors.

usage: python3 -I resolve_references.py <work_dir> [--title-search N] [--max-profiles N]

reads   <work>/references.json            (from extract_manuscript.py)
        <work>/manuscript_profile.json    (optional; authors + editor are marked, never recommended)
writes  <work>/references_resolved.json   per reference: status, doi, OpenAlex id, title, year, venue, authors
        <work>/reference_authors.json     per person: cited refs, author positions, OpenAlex profile summary

What goes out: published reference strings to Crossref (free), DOIs / OpenAlex IDs to OpenAlex (free or 1 credit),
and at most N title searches (10 OpenAlex credits each, default 15). References marked unpublished/submitted/under
review are never sent. The manuscript's own title/abstract/text are never sent.
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (THIS_YEAR, Http, RateLimited, load_json, name_key, names_match, norm_doi, norm_text,  # noqa: E402
                    oa_short, save_json, title_in_text)

WORK_SELECT = "id,doi,display_name,publication_year,authorships,primary_location,cited_by_count"
AUTHOR_SELECT = ("id,display_name,orcid,works_count,cited_by_count,summary_stats,last_known_institutions,"
                 "affiliations,counts_by_year")


def venue_of(w):
    loc = (w or {}).get("primary_location") or {}
    src = loc.get("source") or {}
    return src.get("display_name")


def oa_authors(w):
    out = []
    for a in w.get("authorships") or []:
        au = a.get("author") or {}
        out.append({
            "name": au.get("display_name") or a.get("raw_author_name"),
            "oa_id": oa_short(au.get("id")),
            "orcid": (au.get("orcid") or "").replace("https://orcid.org/", "") or None,
            "position": a.get("author_position"),
            "corresponding": bool(a.get("is_corresponding")),
            "institutions": [i.get("display_name") for i in a.get("institutions") or [] if i.get("display_name")],
        })
    return out


def crossref_authors(item):
    auth = item.get("author") or []
    out = []
    for i, a in enumerate(auth):
        name = " ".join(x for x in [a.get("given"), a.get("family")] if x) or a.get("name")
        if not name:
            continue
        pos = "first" if i == 0 else ("last" if i == len(auth) - 1 else "middle")
        out.append({"name": name, "oa_id": None, "orcid": (a.get("ORCID") or "").rsplit("/", 1)[-1] or None,
                    "position": pos, "corresponding": False,
                    "institutions": [x.get("name") for x in a.get("affiliation") or [] if x.get("name")]})
    return out


def guess_authors(ref):
    names = ref.get("authors_guess") or []
    return [{"name": n, "oa_id": None, "orcid": None,
             "position": "first" if i == 0 else ("last" if i == len(names) - 1 else "middle"),
             "corresponding": False, "institutions": []} for i, n in enumerate(names)]


def resolve(work: Path, title_search: int, http: Http):
    refs = load_json(work / "references.json", [])
    if not refs:
        sys.exit("references.json is empty: run extract_manuscript.py first (or write it by hand).")
    resolved = {r["n"]: {"n": r["n"], "status": "unresolved", "doi": r.get("doi"), "oa_id": None,
                         "title": r.get("title_guess"), "year": r.get("year"), "venue": None,
                         "authors": guess_authors(r), "raw": r["raw"]} for r in refs}

    # 1) DOIs from the text, arXiv ids, else Crossref bibliographic match (validated by title words in the raw string)
    crossref_hits = 0
    for i, r in enumerate(refs, 1):
        if i % 10 == 0:
            print(f"  ... crossref {i}/{len(refs)}", file=sys.stderr, flush=True)
        e = resolved[r["n"]]
        if r.get("unpublished"):
            e["status"] = "skipped_unpublished"
            continue
        if not e["doi"] and r.get("arxiv"):
            e["doi"] = f"10.48550/arxiv.{r['arxiv']}"
        if e["doi"]:
            continue
        data = http.crossref("works", **{"query.bibliographic": r["raw"][:400], "rows": 2,
                                         "select": "DOI,title,author,score,issued,container-title"})
        for item in ((data or {}).get("message") or {}).get("items") or []:
            title = (item.get("title") or [""])[0]
            if title and title_in_text(title, r["raw"], 0.75):
                e.update(doi=norm_doi(item.get("DOI")), title=title, status="crossref",
                         venue=(item.get("container-title") or [None])[0],
                         year=((item.get("issued") or {}).get("date-parts") or [[e["year"]]])[0][0] or e["year"])
                ca = crossref_authors(item)
                if ca:
                    e["authors"] = ca
                crossref_hits += 1
                break

    # 2) OpenAlex works in batches by DOI (1 credit per batch)
    dois = sorted({e["doi"] for e in resolved.values() if e["doi"] and e["status"] != "skipped_unpublished"})
    by_doi = {}
    for i in range(0, len(dois), 40):
        chunk = dois[i:i + 40]
        data = http.openalex("works", filter="doi:" + "|".join(chunk), select=WORK_SELECT, **{"per-page": 50})
        for w in (data or {}).get("results") or []:
            by_doi[norm_doi(w.get("doi"))] = w
    for e in resolved.values():
        w = by_doi.get(e["doi"]) if e["doi"] else None
        if w:
            e.update(status="openalex", oa_id=oa_short(w["id"]), title=w.get("display_name") or e["title"],
                     year=w.get("publication_year") or e["year"], venue=venue_of(w), authors=oa_authors(w),
                     cited_by=w.get("cited_by_count"))

    # 3) Limited OpenAlex title searches for what is still unresolved (conference papers without DOI, etc.)
    used = 0
    # unresolved first (no full names at all), then Crossref-only (names but no OpenAlex ids); newest first
    for e in sorted(resolved.values(), key=lambda x: (x["status"] != "unresolved", -(x["year"] or 0))):
        if used >= title_search:
            break
        if e["status"] not in ("unresolved", "crossref"):
            continue
        t = e.get("title")
        if not t or len(norm_text(t).split()) < 4:
            continue
        data = http.openalex("works", filter=f"title.search:{norm_text(t)[:200]}", select=WORK_SELECT, **{"per-page": 3})
        used += 1
        for w in (data or {}).get("results") or []:
            if title_in_text(w.get("display_name") or "", e["raw"], 0.8):
                e.update(status="openalex", oa_id=oa_short(w["id"]), doi=norm_doi(w.get("doi")) or e["doi"],
                         title=w.get("display_name"), year=w.get("publication_year") or e["year"],
                         venue=venue_of(w), authors=oa_authors(w), cited_by=w.get("cited_by_count"))
                break
    return refs, resolved, crossref_hits, used


def aggregate(resolved, profile):
    ms_authors = [a.get("name") for a in (profile.get("authors") or []) if a.get("name")]
    editor = ((profile.get("editor") or {}).get("name") or "").strip()
    people = {}
    name_only = []
    for e in sorted(resolved.values(), key=lambda x: x["n"]):
        if e["status"] == "skipped_unpublished":
            continue
        for a in e["authors"]:
            if not a.get("name"):
                continue
            ref = {"n": e["n"], "year": e["year"], "position": a["position"], "title": e["title"],
                   "venue": e.get("venue"), "institutions": a.get("institutions") or []}
            if a.get("oa_id"):
                p = people.setdefault(a["oa_id"], {"name": a["name"], "oa_id": a["oa_id"], "orcid": a.get("orcid"),
                                                   "refs": [], "name_variants": set()})
                p["refs"].append(ref)
                p["name_variants"].add(a["name"])
                p["orcid"] = p["orcid"] or a.get("orcid")
            else:
                name_only.append((a, ref))
    # attach name-only authors to a unique OpenAlex person with a compatible name, else keep them by name
    for a, ref in name_only:
        hits = [p for p in people.values() if names_match(a["name"], p["name"])]
        if len(hits) == 1:
            hits[0]["refs"].append(ref)
            hits[0]["name_variants"].add(a["name"])
            continue
        k = "name:" + name_key(a["name"]) + ":" + norm_text(a["name"]).replace(" ", "")
        p = people.setdefault(k, {"name": a["name"], "oa_id": None, "orcid": a.get("orcid"), "refs": [],
                                  "name_variants": set()})
        p["refs"].append(ref)
        p["name_variants"].add(a["name"])
    out = []
    for key, p in people.items():
        refs = p["refs"]
        years = [r["year"] for r in refs if r["year"]]
        first_years = sorted({r["year"] for r in refs if r["position"] == "first" and r["year"]})
        last_inst = next((r["institutions"] for r in sorted(refs, key=lambda r: -(r["year"] or 0)) if r["institutions"]), [])
        is_self = [m for m in ms_authors if names_match(m, p["name"])]
        out.append({
            "key": key, "name": p["name"], "oa_id": p["oa_id"], "orcid": p["orcid"],
            "name_variants": sorted(p["name_variants"]),
            "cited_refs": sorted({r["n"] for r in refs}),
            "n_refs": len({r["n"] for r in refs}),
            "n_first": sum(1 for r in refs if r["position"] == "first"),
            "n_last": sum(1 for r in refs if r["position"] == "last"),
            "first_author_years": first_years,
            "latest_ref_year": max(years) if years else None,
            "institutions_in_refs": last_inst,
            "is_manuscript_author": bool(is_self),
            "matches_manuscript_author": is_self,
            "is_editor": bool(editor) and names_match(editor, p["name"]),
            "refs": refs,
        })
    return out


def add_profiles(people, http: Http, max_profiles: int):
    ranked = sorted([p for p in people if p["oa_id"]], key=lambda p: (-(p["n_first"] + p["n_last"]), -p["n_refs"],
                                                                      -(p["latest_ref_year"] or 0)))
    fetched = 0
    for p in ranked:
        if fetched >= max_profiles and not p["is_manuscript_author"]:
            continue
        a = http.openalex(f"authors/{p['oa_id']}", select=AUTHOR_SELECT)   # singleton: free
        fetched += 1
        if fetched % 25 == 0:
            print(f"  ... author profiles {fetched}", file=sys.stderr, flush=True)
        if not a:
            continue
        lki = a.get("last_known_institutions") or []
        aff_years = [y for af in a.get("affiliations") or [] for y in af.get("years") or []]
        cby = {c["year"]: c.get("works_count", 0) for c in a.get("counts_by_year") or []}
        p["profile"] = {
            "display_name": a.get("display_name"),
            "orcid": (a.get("orcid") or "").replace("https://orcid.org/", "") or None,
            "current_institution": lki[0].get("display_name") if lki else None,
            "country": lki[0].get("country_code") if lki else None,
            "works_count": a.get("works_count"),
            "h_index": (a.get("summary_stats") or {}).get("h_index"),
            "works_last5y": sum(v for y, v in cby.items() if y >= THIS_YEAR - 5),
            "first_year_proxy": min(aff_years) if aff_years else None,
            "openalex_url": f"https://openalex.org/{p['oa_id']}",
        }
        p["orcid"] = p["orcid"] or p["profile"]["orcid"]
    return fetched


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("work_dir")
    ap.add_argument("--title-search", type=int, default=15, help="max OpenAlex title searches (10 credits each)")
    ap.add_argument("--max-profiles", type=int, default=150, help="max OpenAlex author profiles to fetch (free)")
    args = ap.parse_args()
    work = Path(args.work_dir)
    profile = load_json(work / "manuscript_profile.json", {}) or {}
    http = Http(work)
    try:
        refs, resolved, cr_hits, used = resolve(work, args.title_search, http)
        people = aggregate(resolved, profile)
        n_prof = add_profiles(people, http, args.max_profiles)
    except RateLimited as ex:
        sys.exit(f"STOPPED: {ex}")

    people.sort(key=lambda p: (p["is_manuscript_author"] or p["is_editor"], -(p["n_first"] + p["n_last"]),
                               -p["n_refs"], -(p["latest_ref_year"] or 0), p["name"]))
    # manuscript authors as they appear in the references (self-citations): suggests their OpenAlex ids for coi_check
    ms_matches = {}
    for a in profile.get("authors") or []:
        hits = [{"name": p["name"], "oa_id": p["oa_id"], "institution": (p.get("profile") or {}).get("current_institution"),
                 "n_refs": p["n_refs"]} for p in people if p["oa_id"] and names_match(a.get("name", ""), p["name"])]
        ms_matches[a.get("name")] = hits
    save_json(work / "references_resolved.json", {"references": [resolved[k] for k in sorted(resolved)],
                                                   "manuscript_author_matches": ms_matches})
    save_json(work / "reference_authors.json", people)

    st = {}
    for e in resolved.values():
        st[e["status"]] = st.get(e["status"], 0) + 1
    print(f"references: {len(refs)} -> " + ", ".join(f"{k} {v}" for k, v in sorted(st.items())) +
          f" (crossref matches {cr_hits}, OpenAlex title searches {used})")
    print(f"unique reference authors: {len(people)} ({sum(1 for p in people if p['oa_id'])} with OpenAlex id); "
          f"profiles fetched {n_prof}")
    selfc = [p for p in people if p["is_manuscript_author"]]
    if selfc:
        print("self-citations (manuscript authors, excluded): " +
              "; ".join(f"{p['name']} {p['cited_refs']}" for p in selfc))
    for name, hits in ms_matches.items():
        print(f"  manuscript author {name}: OpenAlex matches {[(h['oa_id'], h['institution']) for h in hits] or 'none'}")
    print("\ntop reference authors (lead = first/last author; 1st-yrs = years of first-author cited works; "
          "start = earliest OpenAlex affiliation year, a rough career-start proxy):")
    print(f"{'name':28} {'refs':>4} {'lead':>4} {'latest':>6} {'1st-yrs':14} {'start':>5} {'works':>5}  institution")
    shown = 0
    for p in people:
        if p["is_manuscript_author"] or p["is_editor"]:
            continue
        prof = p.get("profile") or {}
        fy = ",".join(str(y)[2:] for y in p["first_author_years"][-4:])
        print(f"{p['name'][:28]:28} {p['n_refs']:>4} {p['n_first'] + p['n_last']:>4} {p['latest_ref_year'] or '':>6} "
              f"{fy:14} {prof.get('first_year_proxy') or '':>5} {prof.get('works_count') or '':>5}  "
              f"{(prof.get('current_institution') or ', '.join(p['institutions_in_refs'][:1]) or '')[:45]}")
        shown += 1
        if shown >= 45:
            break
    print("\n" + http.summary())


if __name__ == "__main__":
    main()
