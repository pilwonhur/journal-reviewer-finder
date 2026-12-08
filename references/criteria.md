# Selection and ranking criteria

The editor's priorities, in order:

1. **Early-career first.** Young faculty and early-career researchers (postdocs, research scientists) get the highest priority. Senior people are busy and decline more often; early-career researchers usually accept, review carefully, and benefit from the experience.
2. **Reference authors first.** The search starts from the authors of works the manuscript cites. They already know the background the paper builds on.
3. **Expertise is the floor.** A candidate must be able to judge the work. Early-career status never rescues a poor fit: fit below 50 goes to the backup list.
4. **Independence.** Possible conflicts are checked, flagged and listed separately with evidence. They are not dropped silently; the editor decides.
5. **Coverage.** The first invitations together cover every core expertise area the paper needs.
6. **Journal criterion** (asked once in Step 1). A required journal is a hard filter for the main list. A strongly preferred journal adds priority, and the search continues outside it.
7. **Regional balance** (asked once in Step 1). Per-country caps and wanted regions for the first wave, or the whole list. They apply after expertise coverage, the fit floor and COI, never instead of them.

These came from an earlier conference reviewer-assignment tool and the editor's instructions. Journal-specific changes: one manuscript at a time, COI checked, and author-suggested or opposed reviewers are handled.

## Contents
- Career stage: definitions and evidence
- Reference link levels
- Expertise fit rating (anchors)
- Named journals
- Regional balance
- Priority score and sections
- First-wave invitations
- COI screen
- Exclusions
- How many people to research

## Career stage

Record the **position exactly as written on an official page** (`position_title` + `position_source`) and the **PhD year with its source** when findable. Classify from these two facts only. Never infer stage from age, photos, names, or the number of papers. If the facts are missing, use `unknown` (20 points), which is neither a penalty nor a guess.

`young_years` = 10 by default (PhD in or after `current year − 10`).

| Stage | Rule | Typical titles |
|---|---|---|
| `early_faculty` (young faculty) | Independent faculty post **and** PhD ≤ `young_years` ago. If the PhD year is unknown: an entry-level faculty title. | Assistant Professor (tenure-track, research, or teaching track), Lecturer (UK/AU/NZ), Juniorprofessor / tenure-track W2 (DE), Maître de conférences (FR), Ricercatore / RTD-b (IT), 조교수 (KR), 講師 / 助教 (JP). In KR/CN/JP/EU an *Associate* Professor whose PhD is ≤ `young_years` ago also counts; say so in `stage_basis`. |
| `early_researcher` | Non-faculty researcher, PhD ≤ `young_years` ago. | Postdoctoral researcher/fellow, Research Fellow, Research Scientist / Research Engineer (university, institute, or industry lab), junior group leader, Marie Curie / Humboldt fellow. |
| `phd_student` | Enrolled PhD student. | PhD candidate, doctoral researcher. Listed in a separate "if needed" section, never in the main ranking. Needs ≥ 2 relevant first-author papers to be listed at all. |
| `mid` | PhD 10–20 years ago, or (PhD year unknown) mid-rank title. | Associate Professor (US), Senior Lecturer, Reader, Senior Research Scientist, Principal Scientist (≤ 20 yrs). |
| `senior` | PhD > 20 years ago, or a senior title (a full Professor with a PhD ≤ 20 years ago is `mid`; never `early_faculty`, unless the editor sets `young_full_professor: "early"`, below). | Full Professor, Chair / Distinguished / Endowed Professor, Professor Emeritus, department head, institute director. |
| `unknown` | Cannot be determined from sources. | |

Notes:
- A PhD year beats a title. An "Associate Professor" with a 2019 PhD is early; an "Assistant Professor" with a 2008 PhD is not. If you override the title this way, write the reason in `stage_basis`. `build_outputs.py` warns when the PhD year and the stage disagree.
- Industry: use the same PhD-year rule. Without a PhD year, use the title: Research Scientist = early_researcher, Senior/Staff/Principal = mid, Distinguished / VP = senior.
- People move. The newest dated source wins. An old author block showing "PhD student" tells you nothing about today.
- OpenAlex's earliest affiliation year (`first_year_proxy`) is only a pre-screening hint for whom to research first. It is never the basis of a stage.
- **Young full Professors** (an editor setting). In some systems, e.g. many Chinese universities, people become full Professor within a few years of the PhD. By default such a person is `mid` (25 points), so several of the best-fit candidates can sink below the early-career group. With `settings.young_full_professor: "early"` (Step 1 copies a standing default from `editor_profile.json`), `build_outputs.py` counts a full Professor whose PhD is ≤ `young_years` ago as young faculty. The report notes this on each person it affects. Agents still record `mid`; the setting is applied when the report is built, so it can be switched without new research.

## Reference link levels

| Level | Meaning | Points |
|---|---|---|
| `lead` | First or last (senior/corresponding) author of at least one cited work | 20 |
| `coauthor` | Middle author of a cited work | 14 |
| `network` | Not cited, but a recent work of theirs cites ≥ 2 of the manuscript's key references (`network_expand.py`), i.e., active in the same niche | 8 |
| `none` | Found by other web search | 0 |

Self-citations (manuscript authors) never count and are excluded. Close collaborators of the authors often appear in the reference list too, so the COI screen matters most for reference authors.

## Expertise fit (0–100 each, rated from the person's own published work)

Rate after reading the titles and abstracts of their 2–3 most relevant works. Record those works with links. Say in one sentence **what part of the manuscript this person can judge** (`fit.judge`), e.g., "stability proof of the grasp-force controller" or "the human-subject gait experiments".

| Score | topic (problem/application) | method (technique/analysis) |
|---|---|---|
| 90–100 | Has published on the same specific problem | Uses the same core method with comparable depth (e.g., proofs, same estimator family) |
| 70–89 | Same subfield, adjacent problem | Closely related method, or the same method on a different problem |
| 50–69 | Same broad area | Can judge the method's general soundness |
| < 50 | Tangential | Different methodology |

`recency` = relevant works in the last 5 years: ≥ 3 → 100, 2 → 75, 1 → 50, 0 → 20.

`fit = 0.5 topic + 0.3 method + 0.2 recency`. The rating is judgment, so keep it honest and consistent. Do not inflate an early-career person's fit to move them up; the stage points already do that.

## Named journals

Step 1 asks once which journals the reviewers should have published in, and offers the target journal that `extract_manuscript.py` read from the cover page. Skip the question if the request or the editor profile (`journal_preference`) answers it. For journals named in free text without a mode, ask for each whether it is **required** or **strongly preferred**. The report header and the Method sheet state the criterion used, including "none applied (the editor was not asked)".

| Mode | Effect | Search |
|---|---|---|
| required | Main list only includes people with ≥ 1 paper in the journal in the last `journal_years` (5). Good-fit people without one are listed separately ("no required-journal paper"). Several required journals: any one qualifies, unless `settings.journal_require` is `"all"`. | The long-list is built mainly from `journal_authors.py find` and from reference/network authors whose `check` shows such a paper. |
| preferred | +`journal_points` (10) to priority for such a paper. Nobody is filtered out. | Normal search (references, network, web) **plus** the journal's authors. Searching outside the journals is required. |

"All journals in the reference list" is a common choice: `journal_authors.py refs` collects them (journals only, not proceedings), and any one qualifies. With 20–30 journals, the requirement mainly screens out people who publish only at conferences or not at all lately. The report then lists, for each person, only the journals they published in.

The counts come from OpenAlex, using the journal of record (`primary_location`). People without an OpenAlex id are looked up via ORCID; otherwise `journal_record` is filled by hand from their publication list. A missing record shows as "not checked", never as zero. Ten points equals about one reference-link level. Inside the early-career group it reorders people; it never lifts a mid-career person above an early-career one, because the stage gap (20–35) is larger.

## Regional balance

Many editors want reviewers from more than one research community. It reduces the risk of a single-community view and of undisclosed regional or network ties with the authors. Some journals also want reviewers from their home region, or from outside the authors' country. The reference list and the citation network mirror the authors' own community: in one test run all 5 first-wave picks came from the authors' country. So the question is asked in Step 1, before the long-list. Under-represented regions have to be searched on purpose (Step 3, `--country`). Balance cannot be added at the end.

**Country.** The country of the candidate's *current institution*, as its official page shows it (the page cited for the position). It is never inferred from a name, ethnicity or language. `common.country_code()` normalizes the recorded text ("Hong Kong SAR, China" = HK, "Republic of Korea" = KR). Hong Kong, Macao and Taiwan count as their own codes. Regions: East Asia (EAS: CN HK MO TW KR JP MN), Southeast Asia (SEA), South Asia (SAS), Middle East (MDE), Europe (EUR, including UK, CH, NO), North America (NAM: US CA), Latin America (LAM, including MX), Oceania (OCE), Africa (AFR); AME = the Americas.

`settings.region_balance`:

| Key | Meaning | Default |
|---|---|---|
| `mode` | `none`, `wave` (first wave only) or `list` (first wave, and the top-`target` list) | `none` |
| `max_per_country` | at most this many from one country in the first wave | 2 |
| `authors_country_cap` | at most this many from each of the authors' countries (`authors[].country`) in the first wave | = `max_per_country` |
| `want` | at least one person from each: ISO codes (`KR`), region keys (`EUR`), or names ("Europe", "the Americas") | `[]` |

In `list` mode the top list applies the same caps scaled to its size: × target / first wave, so 2 × 15/5 = 6 per country. People moved out stay in the reserve, ranked by priority, with a note. If too few fit, the top list is shorter and the shortfall is reported. It is never padded with over-cap people.

Precedence: COI rules, the fit floor (50) and the diversity rules are never broken for a region. Expertise coverage may exceed a cap, and the report says so. When a wanted region has no recommended candidate who can join, the report says so with ⚠ ("no one from Korea (KR)…; researched N from there"), the same as an uncovered expertise area. Then research more people there; don't relax a rule.

Long-list quota: with a regional balance, give each wanted country or region at least 3 deep-research candidates, since fit losses run at 10–20%.

## Priority score and sections

`priority = stage points + reference points + preferred-journal points + 0.30 × fit`

Stage points: early_faculty 50, early_researcher 45, unknown 20, mid 25, senior 15 (phd_student 30, but students are listed separately).

Examples: young faculty, lead author of a cited work, fit 75 → 50 + 20 + 22.5 = 92.5. Senior, lead author, fit 95 → 15 + 20 + 28.5 = 63.5. Postdoc found by web search, fit 70 → 45 + 0 + 21 = 66. So stage dominates, the reference link comes second, and fit breaks ties within a group.

`build_outputs.py` assigns each candidate to the first matching section:
1. `excluded` set (manuscript author, editor, opposed by authors, already declined), or a COI item with severity `exclude` (lab member or former student of an opposed reviewer): **Excluded**
2. COI status `flagged`: **COI-flagged** (listed with evidence, not ranked)
3. `phd_student`: **PhD students (only if needed)**
4. fit < 50: **Backups (partial fit)**
5. a required journal is set and the person has no paper there in the window: **Good fit, but no paper in the required journal**
6. no usable email (none, unsourced, or not found on the cited page): **Good fit but no usable email**
7. otherwise: **Recommended**, ranked by priority (ties: fit, then name). The top `target` (15) are the recommendation; the rest are reserve.

## First-wave invitations (default 5)

Journals typically need 2–3 reviews, and editors invite in waves. The first wave takes the highest-priority early-career candidates plus one experienced anchor reviewer (mid or senior, `--anchors 1`; use 0 if the editor wants early-career only). Three diversity rules apply: at most one person per institution, at most one per cited paper (two coauthors of the same cited work count as one group), and at most one per research group (`same_group_as`: a former student who moved still counts with their advisor's lab).

**Coverage.** `core_expertise` lists up to 3 areas, called A, B, C in the report. Each candidate's `covers` says which areas they can judge competently, meaning their own work is in that area (roughly topic or method ≥ 70 for it), not just adjacent to it. The first wave is chosen to cover every area:
- first, the best-ranked early-career person for each area;
- then the remaining early-career slots by rank;
- then the anchor, preferring one who covers an area still missing;
- finally, if an area is still missing, the best-ranked recommended person who covers it replaces the lowest-ranked pick whose areas the others already cover.

If nobody recommended covers an area, the report says so with ⚠: research more people for that area rather than accept the gap. Covering an area takes one person; covering it twice is not a goal.

**Regional balance** (when `region_balance.mode` is `wave` or `list`). The caps are kept while the slots above are filled, and the top-up may then come from the reserve. After the coverage step, each wanted region without anyone in the wave gets its best-ranked recommended person. That person takes a slot when one is free, or replaces a pick from the most-represented country. The swap keeps every area covered, the anchor, the diversity rules and the other regional targets. Coverage may exceed a cap; every exceeded cap, missing region or short wave is reported with ⚠.

## COI screen

Checked for every candidate who reaches the deep-research stage:

| Item | How | Result |
|---|---|---|
| Coauthorship with any manuscript author in the last `coi_years` (5) | `coi_check.py` (OpenAlex works of each manuscript author in the window). The agent also notes coauthorship it sees on CVs or publication lists. | flag (OpenAlex id or full-name match); check (initials-only name match) |
| Same institution as any manuscript author | `coi_check.py` on institution names + agent judgment for abbreviations and translations | flag |
| Advisor/advisee, same lab (current or former), same project/grant | Agent: lab pages, CV, dissertation acknowledgments, Mathematics Genealogy | flag, with the URL |
| Author-suggested reviewer | from the editor's input | check (independence note); not separated |
| Same institution or lab as the editor | Agent, from `editor_profile.json` | note only (journals rarely forbid it, but the editor should know) |
| Current lab member, or former student/advisee, of a reviewer the authors opposed | Agent: lab pages, CVs, theses (item `opposed_lab`, severity `exclude`) | excluded |
| Recent coauthor (last `coi_years`) of a reviewer the authors opposed | `coi_check.py` (item `opposed_coauthor`, severity `note`) | kept in the list, marked ⚑ |

"none_found" means nothing was found within the stated coverage. It is not proof of no conflict, so the report says so, and invitees still declare their own conflicts.

## Exclusions (never recommended)

The manuscript's authors; the editor; reviewers the authors opposed (if the editor shares that list) and their current lab members and former students; people who already declined this manuscript; anyone the editor names. Record them with `excluded: "<reason>"` so the report shows that they were considered.

## How many people to research

Losses are typical: about 20–30% to COI, 10–20% to fit, 10% to missing email. For 15 recommendations:
- Long-list about 40 names: about 25 reference authors (lead positions and recent works first) plus 10–20 from the citation network and web search.
- Deep research on about 25–30 of them, chosen so that roughly two-thirds look early-career at pre-screen (recent first-author cited works, recent `first_year_proxy`, junior titles in search snippets). Keep a few strong mid/senior experts for the anchor slot.
- If after research fewer than 15 are recommended, research the next names on the long-list rather than relaxing any rule. Report the shortfall honestly if the pool runs dry.
