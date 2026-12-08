# File formats

## Folder layout

```
<manuscript folder>/reviewers_<YYYYMMDD>[_<manuscript id>]/
├── reviewer_recommendations.md     report for the editor (build_outputs.py)
├── reviewer_recommendations.xlsx   same content as sheets: Recommended, COI-flagged, PhD students, Needs contact,
│                                   Backups, Excluded, Reference authors, Method
└── work/                           working files (keep them; re-runs and follow-ups use them)
    ├── manuscript.txt, front_matter.txt, references.json, references_raw.txt   extract_manuscript.py
    ├── manuscript_meta.json        extract_manuscript.py: target journal, manuscript id, article type from the cover page
    ├── manuscript_profile.json     you write this (below)
    ├── references_resolved.json, reference_authors.json                        resolve_references.py
    ├── network_authors.json        network_expand.py (network_authors_<codes>.json with --country)
    ├── journal_authors.json        journal_authors.py find (only when the editor named journals)
    ├── longlist.json               you write this: names chosen for deep research, with hints
    ├── research/batch_*.json       research agents write these
    ├── research/queries_*.txt      every web search / API query sent (confidentiality audit)
    ├── candidates.json             merge_candidates.py, coi_check.py, verify_contacts.py
    ├── merge_log.json              merge_candidates.py: which batch files were merged (so re-merges skip them)
    ├── coi_coauthors.json          coi_check.py
    └── cache/                      API response cache (re-runs cost no API credits)
```

The whole folder is confidential: it links named people and their contact data to a manuscript under review.

## manuscript_profile.json

The `//` comments below explain the fields; real files are plain JSON without comments.

```json
{
  "manuscript_file": "/abs/path/to/manuscript.pdf",
  "manuscript_id": "TRO-26-1234",            // from the editor or the PDF header; null if unknown
  "journal": "IEEE Transactions on Robotics", // target journal (manuscript_meta.json); fill it even when no journal
                                              // criterion is used
  "title": "...",                             // used only locally and in the report header, never in searches
  "anonymized": false,                        // true if the PDF hides the authors (then authors come from the editor)
  "authors": [
    {"name": "Sam Author", "affiliation": "Example University of Technology", "country": "Country",
     "affiliations": [], "email": "...", "orcid": null, "oa_ids": ["A5012345678"]}
  ],
  "keywords": ["..."],                        // the manuscript's own keywords
  "problem_area": "one sentence",
  "methods": ["..."],
  "application": ["soft grippers", "..."],
  "core_expertise": ["...", "...", "..."],   // at most 3 skills a reviewer needs, called A, B, C in the report;
                                              // make them differ in kind (application, method/theory, validation)
  "search_terms": ["soft robotics", "robotic grasping", "..."],  // broad public field terms
  "key_refs": [3, 7, 12, 15],                 // reference numbers closest to the core contribution
  "editor": {"name": "...", "affiliation": "...", "lab": "..."},
  "journals": [                               // optional: journals the editor wants reviewers to have published in
    {"name": "International Journal of Control, Automation and Systems", "short": "IJCAS", "issn": "1598-6446",
     "mode": "required"}                      // required | preferred (ask the editor); source_id is filled in by
  ],                                          // journal_authors.py
  "preferences": {                            // the Step-1 answers, stated in the report header and Method sheet
    "journals": {"choice": "target", "mode": "preferred", "source": "editor answer"},   // choice: none | target |
                                              // refs | named; source: editor answer | request | editor_profile default
    "region": {"choice": "wave", "source": "editor_profile default"}                     // choice: none | wave | list
  },
  "author_suggested": ["Name"],               // optional, from the editor
  "opposed": [{"name": "Name", "oa_ids": ["A..."]}],   // optional: excluded, with their lab members and former
                                              // students; oa_ids let coi_check.py mark their coauthors (plain names work too)
  "already_contacted": [{"name": "...", "status": "declined"}],   // optional: declined people are excluded
  "settings": {"target": 15, "coi_years": 5, "young_years": 10, "first_wave": 5, "anchors": 1,
               "journal_years": 5, "journal_points": 10, "journal_require": "any",
               "region_balance": {"mode": "wave", "max_per_country": 2, "authors_country_cap": 2,
                                  "want": ["KR", "EUR"]},     // mode none | wave | list (criteria.md "Regional balance")
               "young_full_professor": "mid"}               // mid (default) | early (criteria.md "Career stage")
}
```

`authors[].affiliation`: the institution only, written out in full English ("Massachusetts Institute of Technology", not "MIT, Dept. of ME"). The COI screen compares these strings. `oa_ids`: OpenAlex author ids, from `references_resolved.json → manuscript_author_matches` (self-citations) or an ORCID lookup (`https://api.openalex.org/authors/orcid:<ORCID>`, free). Only add an id after checking the institution, because names alone collide.

`search_terms` must be generic field vocabulary that thousands of papers share. Phrases unique to this manuscript (its method's name, a new acronym, its title words in sequence) must not be used. They are the only manuscript-derived text that may go into web searches.

## Candidate record (research/batch_*.json is a list of these; candidates.json is the merged list)

```json
{
  "id": "C07",                                   // assigned by merge_candidates.py; omit in batches
  "full_name": "Alex Example",                  // fictional example record
  "oa_id": "A5012345678",                        // OpenAlex author id if known
  "position_title": "Postdoctoral Researcher",   // exactly as the source page writes it
  "position_source": "https://www.example-univ.edu/people/...",
  "career_stage": "early_researcher",            // early_faculty | early_researcher | phd_student | mid | senior | unknown
  "phd_year": 2024,
  "phd_institution": "Example Institute of Technology",
  "stage_basis": "Postdoc on university staff page (2025); PhD 2024 per CV",
  "department": "Department of Mechanical Engineering",
  "institution": "Example University",           // full English name, no department
  "country": "Country",
  "email": "alex.example@example-univ.edu",
  "email_source": "https://www.example-univ.edu/people/...",    // a page that literally shows this address
  "phone": "+00 00 0000 0000",
  "phone_source": "https://www.example-univ.edu/people/...",    // a page that literally shows this number
  "homepage": "https://...",
  "profiles": {"google_scholar": "https://scholar.google.com/citations?user=...", "orcid": "0000-0000-0000-0000",
               "dblp": "https://dblp.org/pid/...", "openalex": "https://openalex.org/A...", "linkedin": null},
  "sources": ["reference"],                      // reference | network | web_search | journal_issue | editor | author_suggested
  "reference_link": {"level": "lead", "refs": [1], "detail": "first author of [1] (2024)"},
  "relevant_works": [
    {"title": "...", "year": 2025, "venue": "IEEE TCST", "url": "https://doi.org/..."}
  ],
  "fit": {"topic": 85, "method": 90, "recency": 100,
          "judge": "the grasp-force controller and its stability analysis"},
  "covers": ["B", "C"],                          // core_expertise areas this person can judge competently
  "same_group_as": ["Jane Doe"],                 // other listed candidates from the same lab (current or former)
  "journal_record": {"source": "auto", "window": "2021-2026",    // journal_authors.py check (or "agent", by hand)
                     "journals": {"IJCAS": {"n": 2, "latest": 2025, "works": [{"title": "...", "year": 2025,
                                                                              "url": "https://doi.org/..."}]}}},
  "review_signals": ["Associate Editor of a conference editorial board (2025-)"],
  "coi": {"status": "none_found", "items": [
           {"type": "advisor", "detail": "PhD advisor of author X (dissertation 2021)", "url": "https://...",
            "source": "agent", "severity": "flag"}],
          "coverage": "set by coi_check.py",           // severity: flag | check | note (shown, no effect) |
                                                       // exclude (moves the person to Excluded)
          "dismissed": [{"type": "coauthor", "who": "Jun Li", "reason": "namesake: shared paper is by a different Jun Li"}]},
  "author_suggested": false,
  "excluded": null,                              // or "manuscript author" | "editor" | "opposed by authors" | "declined" | reason
  "notes": "Moved institutions in 2025; older papers show the old address.",
  "checked_at": "2026-12-08",
  "verification": {},                            // set by verify_contacts.py; do not write by hand
  "verification_manual": {                       // optional: a hand check the script cannot repeat (written by the
    "email": {"status": "decoded",               // main thread): manual = seen on the page by hand (e.g. curl);
              "value": "alex.example@example-univ.edu",  // decoded = shown only via the site's own decoder.
              "url": "https://www.example-univ.edu/people/...",  // Counts only while value equals the record.
              "how": "page's tsites email decoder", "checked_at": "2026-12-09"}}
}
```

Field rules:
- Leave a field `null` when nothing reliable was found. Never fill it with a guess. "Not listed publicly" is a valid result for a phone number.
- `email`/`phone` without a source URL are treated as unusable. The source must show the value itself. A page that merely belongs to the person is not enough.
- `coi.items` written by research agents have `"source": "agent"`. `coi_check.py` adds `"source": "auto"` items and sets `status`/`coverage`; it keeps agent items.
- Opposed reviewers: an agent who finds that a candidate is a current lab member or former student/advisee of one writes `{"type": "opposed_lab", "severity": "exclude", "detail": "...", "url": "...", "source": "agent"}`. `coi_check.py` adds `{"type": "opposed_coauthor", "severity": "note"}` for recent coauthors, and the report marks them ⚑.
- `covers` uses the letters of `core_expertise`. Tag an area only when the person's own work is in it. "Could follow it" is not enough.
- `country` is the country of the current institution, as the official page cited for the position shows it, in English. It drives the regional balance and the Country/Region columns. It is never inferred from the person's name.
- `position_title` is verbatim, in the page's language. A translation goes in `stage_basis`, never in brackets after the title.
- `same_group_as` names other candidates who share this person's lab now or did recently: labmates, a former PhD student and their advisor, a postdoc and their host. One wave never takes two of them, even after one of them has moved to another institution. Use it for lab relations only; ordinary coauthors without a shared lab don't count.
- `excluded` people stay in the file so the report can show that they were considered and why they were left out.

## longlist.json (written by you before deep research)

```json
[{"name": "...", "oa_id": "A...", "institution_hint": "...", "why": "first author of [12] (2023); start 2019",
  "reference_link": {"level": "lead", "refs": [12]}, "prescreen": "likely early", "batch": 2}]
```
