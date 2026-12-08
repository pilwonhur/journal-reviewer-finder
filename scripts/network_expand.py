#!/usr/bin/env python3
"""Find researchers active in the manuscript's niche: authors of recent works that cite several of its key references.

usage: python3 -I network_expand.py <work_dir> --key-refs 3,7,12,15 [--since 2022] [--min-cocite 2] [--pages 1]

reads   <work>/references_resolved.json, <work>/reference_authors.json, <work>/manuscript_profile.json (optional)
writes  <work>/network_authors.json

Cost: 1 OpenAlex credit per key reference per page (200 citing works per page). Only OpenAlex work IDs of published
references are sent. Pick 5-12 key references: the works closest to the manuscript's core problem and method,
preferably from the last ~8 years (older classics are cited by everyone and add noise).
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import THIS_YEAR, Http, RateLimited, load_json, names_match, oa_short, save_json  # noqa: E402

SELECT = "id,doi,display_name,publication_year,authorships,primary_location"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("work_dir")
    ap.add_argument("--key-refs", required=True, help="comma-separated reference numbers, e.g. 3,7,12")
    ap.add_argument("--since", type=int, default=THIS_YEAR - 4, help="only citing works published in/after this year")
    ap.add_argument("--min-cocite", type=int, default=2, help="citing work must cite at least this many key refs")
    ap.add_argument("--pages", type=int, default=1, help="pages of 200 citing works per key ref (1 credit each)")
    args = ap.parse_args()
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
                data = http.openalex("works", filter=f"cites:{wid},publication_year:>{args.since - 1}", select=SELECT,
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
    except RateLimited as ex:
        print(f"STOPPED early: {ex}")

    keep = [c for c in citing.values() if len(c["cites"]) >= args.min_cocite]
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
            p = people.setdefault(aid, {"name": name, "oa_id": aid, "works": [], "n_first": 0, "n_last": 0,
                                        "institutions": [], "also_reference_author": aid in ref_people})
            p["works"].append({"title": w.get("display_name"), "year": w.get("publication_year"),
                               "venue": loc.get("display_name"), "doi": w.get("doi"),
                               "position": a.get("author_position"), "cites_key_refs": sorted(c["cites"])})
            p["n_first"] += a.get("author_position") == "first"
            p["n_last"] += a.get("author_position") == "last"
            insts = [i.get("display_name") for i in a.get("institutions") or [] if i.get("display_name")]
            if insts and (not p["institutions"] or (w.get("publication_year") or 0) >= max(x["year"] or 0 for x in p["works"])):
                p["institutions"] = insts
    out = sorted(people.values(), key=lambda p: (-len(p["works"]), -(p["n_first"] + p["n_last"]),
                                                -max(x["year"] or 0 for x in p["works"]), p["name"]))
    for p in out:
        p["n_works"] = len(p["works"])
        p["max_cocite"] = max(len(x["cites_key_refs"]) for x in p["works"])
        p["latest_year"] = max(x["year"] or 0 for x in p["works"])
    save_json(work / "network_authors.json", out)

    print(f"key refs {sorted(key.values())}; citing works since {args.since}: {len(citing)}; "
          f"citing >= {args.min_cocite} key refs: {len(keep)}; their authors: {len(out)}")
    print(f"{'name':28} {'works':>5} {'1st':>3} {'last':>4} {'cocite':>6} {'latest':>6} ref?  institution")
    for p in out[:45]:
        print(f"{p['name'][:28]:28} {p['n_works']:>5} {p['n_first']:>3} {p['n_last']:>4} {p['max_cocite']:>6} "
              f"{p['latest_year']:>6} {'yes' if p['also_reference_author'] else '':4}  {', '.join(p['institutions'][:1])[:45]}")
    print("\n" + http.summary())


if __name__ == "__main__":
    main()
