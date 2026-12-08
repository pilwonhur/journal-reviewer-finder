# journal-reviewer-finder

A [Claude Code](https://claude.com/claude-code) skill for journal editors and associate editors. Give it a manuscript PDF and it suggests potential reviewers. It reads the manuscript's **title, abstract, author list, and reference list**. From them it builds a ranked list of about 15 candidates. Each candidate comes with:

- affiliation, career stage, email and phone, each linked to its public source;
- relevant papers and the part of the manuscript the person can judge;
- conflict-of-interest flags.

The result is delivered as a Markdown report plus an Excel sheet.

The skill only suggests. The editor decides and sends the invitations; the skill never contacts anyone.

## What it reads from the manuscript, and why

| Part of the manuscript | What it is used for |
|---|---|
| **Title and abstract** | A short profile of the problem, the methods, the application, and up to three core expertise areas (A, B, C) a reviewer needs. Every candidate's fit is rated against this profile. The title and abstract stay on your machine. Only generic field terms (e.g. "soft robotics") ever go into a search. |
| **Author list** (names and affiliations) | Keeps the authors out of the list and drives the conflict-of-interest screen: recent coauthorship with any author (default 5 years) and a shared institution. If the PDF's cover page lists *suggested* or *opposed* reviewers, those are read too. |
| **Reference list** | The first source of candidates. References are resolved to published works through Crossref and OpenAlex. Their authors are ranked by how closely their cited work relates to the paper. Recent papers that cite several key references add more people from the same niche. If you ask, the journals the manuscript cites can also serve as a filter ("only people who published in these journals"). |

## How it ranks

1. **Early-career first.** Young faculty and postdocs/early researchers (about 10 years or less since PhD) rank above mid-career and senior people. Career stage comes only from the title on an official page and the PhD year, never from age, photos, or names. PhD students go in a separate "if needed" list.
2. **Reference-list authors first.** Being lead author of a cited work counts most, then coauthor, then citing the key references.
3. **Expertise fit.** Topic, method and recency are rated from each person's own recent papers.
4. **First invitations cover the paper.** The suggested first wave covers every core expertise area. It takes at most one person per institution, cited paper, or research group, plus one experienced "anchor" reviewer.
5. **Journals (asked at the start).** Journals can be *required* (a filter) or *strongly preferred* (a bonus). The skill offers the target journal it reads from the submission-system cover page. "All journals in the reference list" is a valid choice.
6. **Regional balance (asked at the start).** Optional caps per country (e.g. at most 2 from one country, or from the authors' country) and wanted regions (e.g. Korea, Europe, the Americas) for the first invitations. Country means the country of the person's current institution, from its official page; it is never inferred from names. When a region is wanted, the skill searches it on purpose, because the reference list mirrors the authors' own community.

Before any research starts, the skill asks you once about journals and regional balance (one bundled question). It skips the question when your request already answers it, or when your `editor_profile.json` stores a standing default. The report states which criteria were used.

The report shows each candidate's country and the country mix of the top list and the first invitations. It lists these groups separately rather than silently dropping them: COI-flagged people, PhD students, good fits with no usable email, people without a paper in a required journal, and excluded people (with the reason).

## Data handling

- **The manuscript is confidential.** Its title, abstract, unique phrases and author names (combined with topic words) are never put into web searches or API calls. Web searches are logged in the work folder for audit.
- **Contact details come only from public pages that show them.** These include university directories, personal homepages, CVs and paper author blocks. Emails are never guessed from patterns, and people-search or data-broker sites are never used. A second script re-fetches every cited page and checks that the value really appears there.
- **The editor's own email address is never sent anywhere**, including API "polite pool" parameters and User-Agent strings.
- **The output contains personal data linked to a manuscript under review.** Keep it private. `.gitignore` excludes output folders, PDFs, and your editor profile.

## Requirements

- Claude Code with web search and web fetch. The Agent tool is optional but speeds up the research by running it in parallel.
- Python 3.9+ (the scripts use the standard library).
- `openpyxl` for the Excel output.
- `pdftotext` (poppler), PyMuPDF, or `pypdf` to read the PDF.
- Network access to Crossref and OpenAlex. Both are free and work without an account; OpenAlex has a daily anonymous budget. If you have an OpenAlex API key, set `OPENALEX_API_KEY` and the scripts will use it.

## Install

```bash
git clone https://github.com/pilwonhur/journal-reviewer-finder.git ~/.claude/skills/journal-reviewer-finder
pip install openpyxl            # and poppler / PyMuPDF / pypdf if none is installed
```

Optionally, copy `editor_profile.example.json` to `editor_profile.json` and fill it in. Otherwise the skill asks for your name and affiliation on the first run. The profile keeps you out of the list and notes candidates from your own institution. It can also hold standing defaults, so you aren't asked every time:
- `journal_preference`: e.g. target journal strongly preferred;
- `region_balance`: e.g. at most 2 per country in the first wave;
- `young_full_professor`: whether full Professors with a recent PhD count as young faculty.

Set `"default": "apply"` to use a stored preference without asking, `"none"` to never apply one, or `"ask"`.

## Use

In Claude Code, ask in plain language. The skill starts on its own, or you can type `/journal-reviewer-finder`.

```
Find reviewers for this manuscript: /path/to/manuscript.pdf
Suggest 15 reviewers for /path/to/manuscript.pdf; only people who published in the journals in its reference list.
Recommend reviewers for /path/to/manuscript.pdf. Target journal strongly preferred; at most 2 per country, and at least one from Europe.
이 원고 심사위원 후보 찾아줘. 소속이랑 이메일, 전화번호까지 정리해서. /path/to/manuscript.pdf
```

Follow-ups work too: "more early-career people", "drop X", "add Y", "the authors opposed Z", "no senior anchor", "add reviewers from Korea", "count young full professors as early-career".

The output goes into a folder next to the manuscript, `reviewers_<date>_<manuscript-id>/`:

- `reviewer_recommendations.md`: a summary, the suggested first invitations with expertise coverage, the ranked list, a detailed entry per person, the separate lists, and the method and caveats.
- `reviewer_recommendations.xlsx`: the same content as sheets.
- `work/`: intermediate files, caches and search logs.

## Layout

```
SKILL.md                       workflow Claude follows
references/
  criteria.md                  career stages, fit scale, priority formula, COI rules, first-wave rules
  research_playbook.md         where to find positions, emails, phones; what may go into a query
  agent_brief.md               brief template for parallel research agents
  output_spec.md               file formats (manuscript profile, candidate record, outputs)
scripts/
  extract_manuscript.py        title, abstract, authors, references from the PDF (local only)
  resolve_references.py        references -> DOIs / OpenAlex works -> reference authors
  network_expand.py            authors of recent papers citing several key references (optionally per country/region)
  journal_authors.py           named journals: find authors there; check who on the list publishes there
  merge_candidates.py          merge research batches into one candidate file
  coi_check.py                 coauthorship and institution conflict screen
  verify_contacts.py           re-check every email, phone and title on its cited page
  build_outputs.py             ranking, first wave, Markdown report and Excel sheet
  common.py                    shared helpers (HTTP with cache, name matching, country and region codes)
editor_profile.example.json    template for your own editor_profile.json (git-ignored)
LICENSE                        MIT
```

## Limitations

- Publication data comes from OpenAlex and Crossref. Missing or merged author profiles happen, especially for common names. The skill uses a cited paper's ORCID to pick the right profile when Crossref has one, and flags profiles whose field doesn't match the cited work.
- Finding no conflict in public coauthorship data doesn't prove there is none. Invitees should still declare conflicts.
- Phones are often not public, and some institutional pages block automated access. Those fields are left empty and never filled with a guess.

## License

[MIT](LICENSE)
