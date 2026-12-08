#!/usr/bin/env python3
"""Merge research batches (one JSON list per research agent) into <work>/candidates.json.

usage: python3 -I merge_candidates.py <work_dir> [batch.json ...]     (default: <work>/research/*.json)

- Existing candidates keep their ids; new people get the next C## id.
- The same person is recognised by OpenAlex id or ORCID, or by a compatible name at the same institution. Two records
  with compatible names at different institutions are kept apart and reported. They may be namesakes or a person who
  moved; check them by hand.
- For a person found twice, non-empty newer values win, lists are merged, and `excluded` is never cleared.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import load_json, names_match, oa_short, same_institution, save_json  # noqa: E402

LIST_FIELDS = ("relevant_works", "review_signals", "sources", "covers", "same_group_as")


def same_person(a, b):
    if a.get("oa_id") and b.get("oa_id") and oa_short(a["oa_id"]) == oa_short(b["oa_id"]):
        return True
    oa, ob = (a.get("profiles") or {}).get("orcid"), (b.get("profiles") or {}).get("orcid")
    if oa and ob and str(oa)[-19:] == str(ob)[-19:]:
        return True
    return names_match(a.get("full_name", ""), b.get("full_name", "")) and (
        same_institution(a.get("institution"), b.get("institution")) or not a.get("institution") or not b.get("institution"))


def merge_into(old, new):
    for k, v in new.items():
        if k == "id" or v in (None, "", [], {}):
            continue
        if k in LIST_FIELDS and isinstance(v, list):
            seen = {str(x) for x in old.get(k) or []}
            old[k] = (old.get(k) or []) + [x for x in v if str(x) not in seen]
        elif k == "excluded" and old.get("excluded"):
            continue
        elif isinstance(v, dict) and isinstance(old.get(k), dict):
            old[k] = {**old[k], **{kk: vv for kk, vv in v.items() if vv not in (None, "", [], {})}}
        else:
            old[k] = v


def main():
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    work = Path(sys.argv[1])
    files = [Path(x) for x in sys.argv[2:]] or sorted((work / "research").glob("*.json"))
    cands = load_json(work / "candidates.json", []) or []
    nums = [int(c["id"][1:]) for c in cands if str(c.get("id", "")).startswith("C") and c["id"][1:].isdigit()]
    nxt = max(nums, default=0) + 1
    added = merged = 0
    maybe = []
    for f in files:
        batch = load_json(f, [])
        if isinstance(batch, dict):
            batch = batch.get("candidates") or []
        for rec in batch:
            if not rec.get("full_name"):
                continue
            hit = next((c for c in cands if same_person(c, rec)), None)
            if hit:
                merge_into(hit, rec)
                merged += 1
                continue
            for c in cands:
                if names_match(c.get("full_name", ""), rec["full_name"]):
                    maybe.append((c.get("id"), c.get("full_name"), c.get("institution"), rec["full_name"], rec.get("institution")))
            rec = dict(rec)
            rec["id"] = f"C{nxt:02d}"
            nxt += 1
            cands.append(rec)
            added += 1
    save_json(work / "candidates.json", cands)
    print(f"files {len(files)}; added {added}, merged {merged}; total candidates {len(cands)}")
    for m in maybe:
        print(f"  same name, different institution (check: namesake or moved?): {m[0]} {m[1]} @ {m[2]}  vs  new {m[3]} @ {m[4]}")


if __name__ == "__main__":
    main()
