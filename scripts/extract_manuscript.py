#!/usr/bin/env python3
"""Extract text, front matter and the reference list from a manuscript PDF. Local only: nothing is sent anywhere.

usage: python3 -I extract_manuscript.py <manuscript.pdf|.txt> <work_dir>

writes:
  <work>/manuscript.txt        full text
  <work>/front_matter.txt      first ~2 pages (title, authors, affiliations, abstract, keywords) for the agent to read
  <work>/references.json       [{n, raw, doi, arxiv, year, title_guess, authors_guess, unpublished}]
  <work>/references_raw.txt    the reference section as extracted, for checking the split
prints a short report. If the split looks wrong (count far from the last reference number, or 0 entries),
read references_raw.txt yourself and write references.json by hand in the same format.
"""

import re
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from common import THIS_YEAR, norm_doi, save_json  # noqa: E402

HEAD_RE = re.compile(r"^\s*(?:\d+\.?\s*|[IVX]+\.\s*)?(R\s?EFERENCES|References|REFERENCES|Bibliography|BIBLIOGRAPHY|"
                     r"Literature Cited|LITERATURE CITED|Works Cited|Reference List)\s*:?\s*$", re.M)
UNPUB_RE = re.compile(r"\b(submitted|under review|in preparation|in prep\.|unpublished|personal communication|"
                      r"manuscript in preparation|under revision)\b", re.I)
DOI_RE = re.compile(r"10\.\d{4,9}/[^\s\"<>]+")
ARXIV_RE = re.compile(r"(?:arXiv[:\s]*|arxiv\.org/(?:abs|pdf)/)(\d{4}\.\d{4,5})(?:v\d+)?", re.I)
YEAR_RE = re.compile(r"\b(19[5-9]\d|20[0-4]\d)[a-z]?\b")
BIO_RE = re.compile(r"\breceived (?:the|his|her|their) (?:B\.?\s?S|B\.?\s?Sc|B\.?\s?E|M\.?\s?S|M\.?\s?Sc|Ph\.?\s?D|"
                    r"B\.?\s?Eng|M\.?\s?Eng|Dipl|Diploma|Bachelor|Master|doctoral)", re.I)
TAIL_RE = re.compile(r"^\s*(APPENDIX|Appendix|Supplementary|SUPPLEMENTARY|Author Biograph|AUTHOR BIOGRAPH)", re.M)


def pdf_text(pdf: Path) -> str:
    if shutil.which("pdftotext"):
        out = subprocess.run(["pdftotext", "-enc", "UTF-8", str(pdf), "-"], capture_output=True, timeout=180)
        if out.returncode == 0 and len(out.stdout) > 500:
            return out.stdout.decode("utf-8", "replace")
    try:
        import fitz  # PyMuPDF
        with fitz.open(str(pdf)) as doc:
            return "\n".join(page.get_text("text") for page in doc)
    except ImportError:
        pass
    from pypdf import PdfReader
    return "\n".join((p.extract_text() or "") for p in PdfReader(str(pdf)).pages)


def front_matter(text: str) -> str:
    pages = text.split("\f")
    fm = "\n".join(pages[:2]) if len(pages) > 1 else text[:12000]
    return fm[:15000]


def clean(s: str) -> str:
    s = s.replace("\f", " ")
    s = re.sub(r"(\w)-\s*\n\s*(\w)", r"\1\2", s)          # de-hyphenate line breaks
    s = re.sub(r"\s+", " ", s)
    return s.strip()


def find_ref_section(text: str):
    heads = list(HEAD_RE.finditer(text))
    if not heads:
        return None
    start = heads[-1].end()
    body = text[start:]
    m = TAIL_RE.search(body)
    if m and m.start() > 500:
        body = body[:m.start()]
    return body


def split_bracketed(body: str):
    """[1] ... [2] ... with increasing numbers."""
    marks = [(m.start(), int(m.group(1)), m.end()) for m in re.finditer(r"(?:^|\n|\s)\[(\d{1,3})\]\s*", body)]
    entries, expected, pos_list = [], 1, []
    for start, n, end in marks:
        if n == expected:
            pos_list.append((n, start, end))
            expected += 1
    for i, (n, start, end) in enumerate(pos_list):
        stop = pos_list[i + 1][1] if i + 1 < len(pos_list) else len(body)
        entries.append((n, body[end:stop]))
    return entries


def split_numbered(body: str):
    """1. Author ... / 1 Author ... at line starts with increasing numbers."""
    marks = [(m.start(), int(m.group(1)), m.end()) for m in re.finditer(r"(?m)^\s*(\d{1,3})\.?\s+(?=[A-ZÀ-ɏ])", body)]
    entries, expected, pos_list = [], 1, []
    for start, n, end in marks:
        if n == expected:
            pos_list.append((n, start, end))
            expected += 1
    for i, (n, start, end) in enumerate(pos_list):
        stop = pos_list[i + 1][1] if i + 1 < len(pos_list) else len(body)
        entries.append((n, body[end:stop]))
    return entries


def split_author_year(body: str):
    """Author-year lists: a new entry starts at a line 'Surname, X.' / 'Surname X,' after a line that ended an entry."""
    lines = [ln.rstrip() for ln in body.splitlines()]
    entries, cur = [], []
    start_re = re.compile(r"^[A-ZÀ-ɏ][\w'’\-]+(?: [A-Z][\w'’\-]+)?,\s+(?:[A-Z]\.|[A-Z][a-z]+)")
    for ln in lines:
        if not ln.strip():
            continue
        if cur and start_re.match(ln.strip()) and YEAR_RE.search(" ".join(cur)) and re.search(r"[.)\d]\s*$", cur[-1]):
            entries.append(" ".join(cur))
            cur = []
        cur.append(ln.strip())
    if cur:
        entries.append(" ".join(cur))
    return [(i + 1, e) for i, e in enumerate(entries)]


def guess_title_authors(raw: str):
    # IEEE: A. Author, B. Author, and C. Author, “Title,” in ...
    m = re.search(r"[“\"](.{8,300}?)[,.]?[”\"]", raw)
    if m:
        authors = raw[:m.start()].strip().rstrip(",")
        return m.group(1).strip().rstrip(","), authors
    # APA-like: Author, A., & Author, B. (2020). Title. Journal
    m = re.search(r"\((19|20)\d\d[a-z]?\)\.?\s*(.{8,300}?)[.?!]\s", raw)
    if m:
        return m.group(2).strip(), raw[:m.start()].strip()
    # Springer/Elsevier numbered: Author A, Author B (2020) Title. Journal
    m = re.search(r"\((19|20)\d\d[a-z]?\)\s*(.{8,300}?)\.\s", raw)
    if m:
        return m.group(2).strip(), raw[:m.start()].strip()
    # Elsevier author-year: Surname, X., Surname, Y., 2024. Title. Journal
    m = re.match(r"(.{3,600}?),\s*(?:19|20)\d\d[a-z]?\.\s*(.{8,300}?)[.?!]\s", raw)
    if m:
        return m.group(2).strip(), m.group(1).strip()
    return None, None


def split_author_list(s):
    if not s:
        return []
    s = re.sub(r"\bet al\.?", "", s)
    s = re.sub(r"\s+(and|&)\s+", ", ", s)
    parts = [p.strip(" .;") for p in s.split(",") if p.strip(" .;")]
    out = []
    i = 0
    while i < len(parts):
        p = parts[i]
        # 'Smith, J.' style: family then initials as separate comma items
        if i + 1 < len(parts) and re.fullmatch(r"(?:[A-Z]\.?(?:[a-z]\.?)?\s?-?)+", parts[i + 1]) and not re.search(r"\b[A-Z]\.", p):
            out.append(f"{parts[i + 1]} {p}")
            i += 2
            continue
        out.append(p)
        i += 1
    return [o for o in out if 2 <= len(o) <= 60 and not re.search(r"\d", o)][:30]


def join_doi(raw):
    """Rejoin a DOI that a line break split: '10.1109/TRO. 2007.904907' or '10.1109/TIE.2008. 2011621'."""
    prev = None
    while prev != raw:
        prev = raw
        raw = re.sub(r"(10\.\d{4,9}/\S*?\.)\s+(\d)", r"\1\2", raw)
    return re.sub(r"(10\.\d{4,9}/)\s+(\d{4,})", r"\1\2", raw)


def parse_entry(n, raw):
    raw = clean(raw)
    m = BIO_RE.search(raw)
    if m and m.start() > 80:          # biography pasted after the last reference
        cut = raw.rfind(".", 0, m.start())
        raw = raw[:cut + 1] if cut > 60 else raw[:m.start()]
    doi = DOI_RE.search(join_doi(raw))
    arx = ARXIV_RE.search(raw)
    years = [y for y in YEAR_RE.findall(raw) if int(y[:4]) <= THIS_YEAR + 1]   # drop page numbers like 2030
    title, authors = guess_title_authors(raw)
    return {
        "n": n,
        "raw": raw[:1200],
        "doi": norm_doi(doi.group(0)) if doi else None,
        "arxiv": arx.group(1) if arx else None,
        "year": int(years[-1][:4]) if years else None,
        "title_guess": title,
        "authors_guess": split_author_list(authors),
        "unpublished": bool(UNPUB_RE.search(raw)),
    }


def main():
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    src, work = Path(sys.argv[1]), Path(sys.argv[2])
    work.mkdir(parents=True, exist_ok=True)
    text = src.read_text(encoding="utf-8", errors="replace") if src.suffix.lower() in (".txt", ".md") else pdf_text(src)
    (work / "manuscript.txt").write_text(text, encoding="utf-8")
    (work / "front_matter.txt").write_text(front_matter(text), encoding="utf-8")

    body = find_ref_section(text)
    if body is None:
        save_json(work / "references.json", [])
        print(f"text: {len(text)} chars. No reference heading found: read manuscript.txt and write references.json by hand.")
        return
    (work / "references_raw.txt").write_text(body, encoding="utf-8")
    candidates = [("bracketed", split_bracketed(body)), ("numbered", split_numbered(body)), ("author-year", split_author_year(body))]
    style, entries = max(candidates, key=lambda c: len(c[1]) if c[0] != "author-year" else len(c[1]) * 0.6)
    refs = [parse_entry(n, raw) for n, raw in entries if clean(raw)]
    save_json(work / "references.json", refs)

    n_doi = sum(1 for r in refs if r["doi"])
    n_unpub = sum(1 for r in refs if r["unpublished"])
    years = [r["year"] for r in refs if r["year"]]
    print(f"text: {len(text)} chars, pages ~{text.count(chr(12)) + 1}")
    print(f"references: {len(refs)} entries (style: {style}); with DOI {n_doi}; arXiv {sum(1 for r in refs if r['arxiv'])}; "
          f"unpublished/under review {n_unpub} (never sent to external services)")
    if years:
        print(f"reference years: {min(years)}-{max(years)}, median {sorted(years)[len(years) // 2]}")
    for r in refs[:3] + refs[-2:]:
        print(f"  [{r['n']}] {r['raw'][:150]}")
    if len(refs) < 5:
        print("WARNING: very few entries parsed. Read references_raw.txt and write references.json by hand.")


if __name__ == "__main__":
    main()
