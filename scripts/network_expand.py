#!/usr/bin/env python3
"""Find researchers active in the manuscript's niche: authors of recent works that cite several of its key references.

usage: python3 -I network_expand.py <work_dir> --key-refs 3,7,12,15 [--since 2022] [--min-cocite 2] [--pages 1]
                                     [--country KR,EUR --min-cocite 1] [--query '"term a" OR "term b"'] [--out FILE]

reads   <work>/references_resolved.json, <work>/reference_authors.json, <work>/manuscript_profile.json (optional)
writes  <work>/network_authors.json   (with --country: network_authors_<codes>.json, so the main list is kept)

Cost: 1 OpenAlex credit per key reference per page (200 citing works per page); --query adds 10 per page. Only OpenAlex
work IDs of published references, country codes and generic field terms are sent. Pick 5-12 key references: the works
closest to the manuscript's core problem and method, preferably from the last ~8 years (older classics are cited by
everyone and add noise).

Regional balance (--country): only works with an author at an institution in those countries (ISO codes such as KR,
or region keys such as EUR, NAM, EAS; see common.REGIONS), and only the authors who are at such an institution on that
work. Use --min-cocite 1, since a country slice is small. --query adds works that match generic field terms (a boolean
OpenAlex search expression) without needing to cite a key reference: one query per core area works best.
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (THIS_YEAR, Http, RateLimited, load_json, names_match, oa_short,  # noqa: E402
                    openalex_country_filter, save_json)

SELECT = "id,doi,display_name,publication_year,authorships,primary_location"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("work_dir")
    ap.add_argument("--key-refs", required=True, help="comma-separated reference numbers, e.g. 3,7,12")
    ap.add_argument("--since", type=int, default=THIS_YEAR - 4, help="only citing works published in/after this year")
    ap.add_argument("--min-cocite", type=int, default=2, help="citing work must cite at least this many key refs")
    ap.add_argument("--pages", type=int, default=1, help="pages of 200 citing works per key ref (1 credit each)")
    ap.add_argument("--country", default=None, help="comma-separated ISO country codes or region keys (KR,EUR,NAM)")
    ap.add_argument("--query", default=None, help="also: works matching this search of generic field terms "
                                                  "(10 credits per page)")
    ap.add_argument("--out", default=None, help="output file name in the work dir")
    args = ap.parse_args()
    countries = openalex_country_filter([x for x in (args.country or "").split(",") if x.strip()])
    if args.country and not countries:
        sys.exit(f"--country {args.country}: no known country code or region key")
    cset = set(countries.split("|")) if countries else None
    cfilt = f",authorships.institutions.country_code:{countries}" if countries else ""
    out_name = args.out or ("network_authors_" + args.country.replace(",", "_").upper() + ".json" if args.country
                            else "network_authors.json")
    work = Path(args.work_dir)
    res = load_json(work / "references_resolved.json")
    if not res:
        sys.exit("run resolve_references.py first")
    profile = load_json(work / "manuscript_profile.json", {}) or {}
    ms_names = [a.get("name") for a in profile.get("authors") or [] if a.get("name")]
    ms_ids = {oa_short(i) for a in profile.get("authors") or []
              for i in (a.get("oa_ids") or []) + ([a["oa_id"]] if a.get("oa_id") else []) if i}
    editor = ((profile.get("editor") or {}).get("name") or "").strip()
    ref_people = {p["oa_id"] for p in load_json(work / "reference_authors.json", []) if p.get("oa_id")}

    wanted = [int(x) for x in args.key_refs.split(",") if x.strip()]
    by_n = {r["n"]: r for r in res["references"]}
    key = {}
    for n in wanted:
        r = by_n.get(n)
        if not r or not r.get("oa_id"):
            print(f"  [{n}] not resolved to OpenAlex; skipped")
            continue
        key[r["oa_id"]] = n
    if not key:
        sys.exit("none of the key references has an OpenAlex id")

    http = Http(work)
    citing = {}
    try:
        for wid, n in key.items():
            seen = 0
            for page in range(1, args.pages + 1):   # page numbers: anonymous cursor paging past page 1 is refused
                data = http.openalex("works", filter=f"cites:{wid},publication_year:>{args.since - 1}{cfilt}", select=SELECT,
                                     sort="publication_date:desc", page=page, **{"per-page": 200})
                if not data:
                    if page > 1:
                        print(f"  warning: page {page} of the works citing {wid} failed; list may be incomplete")
                    break
                for w in data.get("results") or []:
                    c = citing.setdefault(oa_short(w["id"]), {"w": w, "cites": set()})
                    c["cites"].add(n)
                seen += len(data.get("results") or [])
                if len(data.get("results") or []) < 200 or seen >= ((data.get("meta") or {}).get("count") or 0):
                    break
        if args.query:
            for page in range(1, args.pages + 1):
                data = http.openalex("works", filter=f"publication_year:>{args.since - 1}{cfilt}", search=args.query,
                                     select=SELECT, page=page, **{"per-page": 200})
                if not data:
                    break
                for w in data.get("results") or []:
                    citing.setdefault(oa_short(w["id"]), {"w": w, "cites": set()})["query"] = True
                if len(data.get("results") or []) < 200:
                    break
    except RateLimited as ex:
        print(f"STOPPED early: {ex}")

    keep = [c for c in citing.values() if len(c["cites"]) >= args.min_cocite or c.get("query")]
    people = {}
    for c in keep:
        w = c["w"]
        loc = (w.get("primary_location") or {}).get("source") or {}
        for a in w.get("authorships") or []:
            au = a.get("author") or {}
            aid, name = oa_short(au.get("id")), au.get("display_name")
            if not aid or not name:
                continue
            if aid in ms_ids or any(names_match(m, name) for m in ms_names) or (editor and names_match(editor, name)):
                continue
            a_cc = {i.get("country_code") for i in a.get("institutions") or [] if i.get("country_code")}
            if cset is not None and not (a_cc & cset):
                continue                          # a coauthor from elsewhere on a work found by the country filter
            p = people.setdefault(aid, {"name": name, "oa_id": aid, "works": [], "n_first": 0, "n_last": 0,
                                        "institutions": [], "countries": [], "also_reference_author": aid in ref_people})
            p["works"].append({"title": w.get("display_name"), "year": w.get("publication_year"),
                               "venue": loc.get("display_name"), "doi": w.get("doi"),
                               "position": a.get("author_position"), "cites_key_refs": sorted(c["cites"]),
                               "field_terms": bool(c.get("query"))})
            p["n_first"] += a.get("author_position") == "first"
            p["n_last"] += a.get("author_position") == "last"
            insts = [i.get("display_name") for i in a.get("institutions") or [] if i.get("display_name")]
            if insts and (not p["institutions"] or (w.get("publication_year") or 0) >= max(x["year"] or 0 for x in p["works"])):
                p["institutions"] = insts
                p["countries"] = sorted(a_cc)
    out = sorted(people.values(), key=lambda p: (-len(p["works"]), -(p["n_first"] + p["n_last"]),
                                                -max(x["year"] or 0 for x in p["works"]), p["name"]))
    for p in out:
        p["n_works"] = len(p["works"])
        p["max_cocite"] = max(len(x["cites_key_refs"]) for x in p["works"])
        p["n_field_terms"] = sum(1 for x in p["works"] if x["field_terms"])
        p["latest_year"] = max(x["year"] or 0 for x in p["works"])
    save_json(work / out_name, out)

    print(f"key refs {sorted(key.values())}; works since {args.since}"
          + (f" with an author in {countries}" if countries else "") + f": {len(citing)}; "
          f"citing >= {args.min_cocite} key refs" + (" or matching the field terms" if args.query else "")
          + f": {len(keep)}; their authors" + (" at an institution there" if countries else "") + f": {len(out)}")
    print(f"wrote {work / out_name}")
    print(f"{'name':28} {'works':>5} {'1st':>3} {'last':>4} {'cocite':>6} {'latest':>6} ref?  cc  institution")
    for p in out[:45]:
        print(f"{p['name'][:28]:28} {p['n_works']:>5} {p['n_first']:>3} {p['n_last']:>4} {p['max_cocite']:>6} "
              f"{p['latest_year']:>6} {'yes' if p['also_reference_author'] else '':4} {','.join(p['countries'])[:5]:3} "
              f"{', '.join(p['institutions'][:1])[:45]}")
    print("\n" + http.summary())


if __name__ == "__main__":
    main()
