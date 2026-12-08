#!/usr/bin/env python3
"""Conflict-of-interest screen: recent coauthorship with any manuscript author, and shared institution.

usage: python3 -I coi_check.py <work_dir> [--years 5]

reads   <work>/manuscript_profile.json   authors[].name/affiliation and, if known, authors[].oa_ids (list of OpenAlex
                                         author ids; one person can have several split profiles)
                                         opposed[] (names, or {name, oa_ids}): reviewers the authors opposed
        <work>/candidates.json           candidate records (see references/output_spec.md)
writes  <work>/candidates.json           each candidate's `coi` block: auto items are recomputed, agent items kept
        <work>/coi_coauthors.json        the manuscript authors' (and opposed reviewers') coauthors in the window

Opposed reviewers: their recent coauthors get an "opposed_coauthor" item with severity "note" (shown as a visible flag;
the candidate stays). Their current lab members and former students are excluded, but that relation comes from the
research agents ("opposed_lab" item, severity "exclude"), because OpenAlex does not record supervision.

Cost: 1 OpenAlex credit per page of 200 works per manuscript author or opposed reviewer (usually 1-3 each).
The screen is only as complete as OpenAlex: "none_found" is not proof of no conflict. The coverage line says what was
checked. Advisor/student and same-lab relations come from the research agents (agent items), not from this script.
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import (THIS_YEAR, Http, RateLimited, load_json, names_match, oa_short, same_institution,  # noqa: E402
                    save_json, split_name)


def spelled_out(name):
    """True if the given name is written out ('Seo Yeon Park'), not initials only ('S. Y. Park')."""
    given, _ = split_name(name or "")
    return any(len(t) > 1 for t in given)


def author_ids(a):
    ids = a.get("oa_ids") or ([a["oa_id"]] if a.get("oa_id") else [])
    return [oa_short(i) for i in ids if i]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("work_dir")
    ap.add_argument("--years", type=int, default=None, help="coauthorship window in years (default: profile setting or 5)")
    args = ap.parse_args()
    work = Path(args.work_dir)
    profile = load_json(work / "manuscript_profile.json")
    cands = load_json(work / "candidates.json")
    if not profile or cands is None:
        sys.exit("need manuscript_profile.json and candidates.json in the work dir")
    years = args.years or int((profile.get("settings") or {}).get("coi_years") or 5)
    since = THIS_YEAR - years
    http = Http(work)

    def collect(person, ids, into):
        """Add the coauthors of `person` (OpenAlex ids `ids`) in the window to `into`; return works seen."""
        n_works = 0
        for aid in ids:
            seen = 0
            for page in range(1, 6):        # page numbers: anonymous cursor paging past page 1 is refused (HTTP 401)
                data = http.openalex("works", filter=f"authorships.author.id:{aid},publication_year:>{since - 1}",
                                     select="id,doi,display_name,publication_year,authorships", page=page,
                                     **{"per-page": 200})
                if not data:
                    if page > 1:
                        print(f"  warning: page {page} of {person}'s works failed; coauthor list may be incomplete")
                    break
                for w in data.get("results") or []:
                    n_works += 1
                    for au in w.get("authorships") or []:
                        cid = oa_short((au.get("author") or {}).get("id"))
                        cname = (au.get("author") or {}).get("display_name")
                        if not cid or cid in ids:
                            continue
                        c = into.setdefault(cid, {"name": cname, "with": {}})
                        c["with"].setdefault(person, []).append({"title": w.get("display_name"),
                                                                 "year": w.get("publication_year"),
                                                                 "url": w.get("doi") or w.get("id")})
                seen += len(data.get("results") or [])
                if len(data.get("results") or []) < 200 or seen >= ((data.get("meta") or {}).get("count") or 0):
                    break
        return n_works

    authors = profile.get("authors") or []
    coauthors = {}          # oa_id -> {name, with: {ms author name: [works]}}
    ms_insts = {}           # ms author name -> [institution strings]
    covered, uncovered, stopped = [], [], None
    for a in authors:
        name = a.get("name")
        ms_insts[name] = [x for x in [a.get("affiliation")] + (a.get("affiliations") or []) if x]
        ids = author_ids(a)
        if not ids:
            uncovered.append(name)
            continue
        try:
            for aid in ids:
                prof = http.openalex(f"authors/{aid}", select="id,display_name,last_known_institutions")
                for inst in (prof or {}).get("last_known_institutions") or []:
                    if inst.get("display_name"):
                        ms_insts[name].append(inst["display_name"])
            n_works = collect(name, ids, coauthors)
        except RateLimited as ex:
            stopped = str(ex)
            uncovered.append(name)
            break
        covered.append(f"{name} ({n_works} works)")

    opposed = [o if isinstance(o, dict) else {"name": o} for o in profile.get("opposed") or []]
    opp_coauthors, opp_covered, opp_uncovered = {}, [], []
    opp_ids = set()
    for o in opposed:
        ids = author_ids(o)
        opp_ids |= set(ids)
        if not ids or stopped:
            opp_uncovered.append(o.get("name"))
            continue
        try:
            opp_covered.append(f"{o.get('name')} ({collect(o.get('name'), ids, opp_coauthors)} works)")
        except RateLimited as ex:
            stopped = str(ex)
            opp_uncovered.append(o.get("name"))
    save_json(work / "coi_coauthors.json", {"since": since, "coauthors": coauthors, "ms_institutions": ms_insts,
                                            "opposed_coauthors": opp_coauthors})

    by_name = {}
    for cid, c in coauthors.items():
        by_name.setdefault(c["name"], []).append(cid)

    coverage = (f"OpenAlex coauthorship {since}-{THIS_YEAR} with: {', '.join(covered) or 'none'}"
                + (f"; NOT checked (no OpenAlex id): {', '.join(uncovered)}" if uncovered else "")
                + "; institution compared with all listed author affiliations"
                + (f"; coauthors of opposed reviewers checked: {', '.join(opp_covered)}" if opp_covered else "")
                + (f"; opposed reviewers NOT checked (no OpenAlex id): {', '.join(opp_uncovered)}"
                   if opp_uncovered else ""))
    opp_by_name = {}
    for cid, c in opp_coauthors.items():
        opp_by_name.setdefault(c["name"], []).append(cid)
    n_flag = n_check = 0
    for c in cands:
        if c.get("excluded"):
            continue
        coi = c.setdefault("coi", {})
        items = [i for i in coi.get("items") or [] if i.get("source") != "auto"]
        cid = oa_short(c.get("oa_id"))
        hits = []
        if cid and cid in coauthors:
            hits = [(cid, "id")]
        else:
            for nm, ids in by_name.items():
                if nm and names_match(c.get("full_name", ""), nm):
                    hits += [(i, "name") for i in ids]
        # coi.dismissed: [{"type": "coauthor"|"same_institution", "who": "<OpenAlex id, name or institution>",
        # "reason": "..."}] keeps a checked-and-rejected automatic match from coming back on re-runs
        dismissed = coi.get("dismissed") or []
        dis_co = [d.get("who", "") for d in dismissed if d.get("type") == "coauthor"]
        dis_inst = any(d.get("type") == "same_institution" for d in dismissed)
        hits = [(h, how) for h, how in hits
                if not any(w == h or names_match(w, coauthors[h]["name"] or "") for w in dis_co if w)]
        for hid, how in hits:
            for ms_name, works in coauthors[hid]["with"].items():
                w = sorted(works, key=lambda x: -(x["year"] or 0))
                # an OpenAlex id match is firm; a name match is firm only when both given names are spelled out
                strong = how == "id" or (spelled_out(c.get("full_name")) and spelled_out(coauthors[hid]["name"]))
                items.append({"type": "coauthor", "source": "auto", "severity": "flag" if strong else "check",
                              "detail": f"coauthored {len(works)} work(s) with {ms_name} since {since}, latest "
                                        f"{w[0]['year']}: \"{(w[0]['title'] or '')[:90]}\""
                                        + ("" if how == "id" else " (matched by name; confirm it is the same person)"),
                              "url": w[0]["url"]})
        for ms_name, insts in ms_insts.items():
            if not dis_inst and any(same_institution(c.get("institution"), i) for i in insts):
                items.append({"type": "same_institution", "source": "auto", "severity": "flag",
                              "detail": f"same institution as author {ms_name} ({c.get('institution')})", "url": None})
                break
        ohits = []                                  # coauthorship with an opposed reviewer (by id; by full name only)
        if cid and cid in opp_coauthors:
            ohits = [cid]
        elif not (cid and cid in opp_ids):
            for nm, ids in opp_by_name.items():
                if nm and spelled_out(nm) and spelled_out(c.get("full_name")) and names_match(c.get("full_name", ""), nm):
                    ohits += ids
        ohits = [h for h in ohits if not any(w == h or names_match(w, opp_coauthors[h]["name"] or "") for w in dis_co if w)]
        for hid in ohits:
            for opp_name, works in opp_coauthors[hid]["with"].items():
                w = sorted(works, key=lambda x: -(x["year"] or 0))
                items.append({"type": "opposed_coauthor", "source": "auto", "severity": "note",
                              "detail": f"coauthored {len(works)} work(s) with opposed reviewer {opp_name} since "
                                        f"{since}, latest {w[0]['year']}: \"{(w[0]['title'] or '')[:90]}\"",
                              "url": w[0]["url"]})
        if c.get("author_suggested"):
            items.append({"type": "author_suggested", "source": "auto", "severity": "check",
                          "detail": "suggested by the authors at submission", "url": None})
        sev = {i.get("severity", "flag") for i in items}          # "note" and "exclude" do not set a COI status
        coi["items"] = items
        coi["status"] = "flagged" if "flag" in sev else ("check" if "check" in sev else "none_found")
        coi["coverage"] = coverage
        n_flag += coi["status"] == "flagged"
        n_check += coi["status"] == "check"
    save_json(work / "candidates.json", cands)

    print(f"window {since}-{THIS_YEAR}; manuscript authors checked: {len(covered)}/{len(authors)}"
          + (f" (not checked: {', '.join(uncovered)})" if uncovered else ""))
    n_opp = sum(1 for c in cands if not c.get("excluded") and any(i.get("type") == "opposed_coauthor"
                                                                   for i in c["coi"]["items"]))
    if opposed:
        print(f"opposed reviewers checked: {len(opp_covered)}/{len(opposed)}; candidates who coauthored with one: {n_opp}")
    print(f"coauthors found in window: {len(coauthors)}; candidates flagged {n_flag}, to check {n_check}, "
          f"none found {sum(1 for c in cands if not c.get('excluded')) - n_flag - n_check}")
    for c in cands:
        if not c.get("excluded") and (c["coi"]["status"] != "none_found" or c["coi"]["items"]):
            print(f"  {c.get('id', '?')} {c.get('full_name')}: {c['coi']['status']} - " +
                  "; ".join(i["detail"] for i in c["coi"]["items"])[:220])
    if stopped:
        print(f"STOPPED early: {stopped}")
    print(http.summary())


if __name__ == "__main__":
    main()
