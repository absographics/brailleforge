"""Assembly + export pipeline (spec Stages 5-9).

Canonical order: Index (fehrist) -> Title Page -> Book Pages (form-feed-only
separator line between every block) -> Back Cover. Then:
normalize -> wrap (braille-cell exact) -> encode -> 6 QA audits -> bundle.
"""
import csv
import html
import io
import json
import os

from . import arabic_engine as ae
from . import braille_engine as be
from . import normalizer as nz
from . import qa_auditor as qa

PAGE_BREAK_MARKER = "=== page break ==="
VERIFIED_SAMPLE_PATH = os.path.join(os.path.dirname(__file__), "verified_sample.json")


def load_verified_sample():
    try:
        with open(VERIFIED_SAMPLE_PATH, encoding="utf-8") as f:
            return json.load(f)
    except OSError:
        return None


def build_index_lines(index_entries):
    lines = ["fehrist"]
    for e in index_entries:
        lines.append(f"sabak {e['sabak']} {e['heading']} page {e['book_page']}")
    return lines


def project_from_state(state):
    """Convert UI state (pages keyed by PDF page number) into a pipeline
    project dict. Book page = pdf page - offset for BOOK_CONTENT pages."""
    offset = state.get("offset", 1)
    title_lines, back_lines, pages = [], [], []
    heading_marks = []  # (pdf_page, line_index, heading_text, book_page)
    for pdf_s in sorted(state.get("pages", {}), key=lambda x: int(x)):
        pdf = int(pdf_s)
        pg = state["pages"][pdf_s]
        role = pg.get("role", "BOOK_CONTENT")
        # NOTE: no rstrip here - a page whose last printed line is blank is
        # stored as text ending in "\n" (join of [..., ""]), and stripping it
        # would silently delete a printed blank line (93 such pages in the
        # Asan Sarf fixture). Writers must store join-exact text; the web
        # app removes exactly one artifact trailing newline at save time.
        text = pg.get("text") or ""
        lines = text.split("\n") if text != "" else []
        if role == "TITLE_PAGE":
            title_lines = lines
        elif role == "BACK_COVER":
            back_lines = lines
        elif role == "BOOK_CONTENT":
            book = pdf - offset
            pages.append({"book_page": book, "lines": lines})
            for li in pg.get("headings", []):
                if 0 <= li < len(lines):
                    heading_marks.append((pdf, li, lines[li], book))
        # FRONT_COVER / SKIP are excluded from the .brf by default
    pages.sort(key=lambda p: p["book_page"])
    index = state.get("index")
    if not index:
        index = [{"sabak": i + 1, "heading": h, "book_page": b}
                 for i, (_pdf, _li, h, b) in enumerate(sorted(heading_marks))]
    return {
        "slug": state["slug"],
        "title": state.get("title", ""),
        "author": state.get("author", ""),
        "publisher": state.get("publisher", ""),
        "max_cells": int(state.get("max_cells", 40)),
        "mode": state.get("mode", "urdu-roman"),
        "normalizer": state.get("normalizer") or {},
        "title_page": title_lines,
        "pages": pages,
        "back_cover": back_lines,
        "index": index,
        "flagged": state.get("flags", []),
    }


def _merge_logs(logs):
    counts, examples = {}, {}
    for lg in logs:
        for k, v in lg.get("counts", {}).items():
            counts[k] = counts.get(k, 0) + v
        for k, v in lg.get("examples", {}).items():
            examples.setdefault(k, [])
            for ex in v:
                if len(examples[k]) < 8:
                    examples[k].append(ex)
    return {"counts": counts, "examples": examples}


def run_pipeline(project, out_dir):
    """Run the full pipeline for a project dict; write the export bundle into
    out_dir; return a result dict with stats, normalization log and audits.

    mode "urdu-roman" (default): the original Roman Urdu path, unchanged.
    mode "arabic-mixed": Arabic-script book encoded with the Arabic braille
    table, Urdu glosses in ⟦ ⟧ encoded with the English table — see
    _run_arabic_pipeline and arabic_engine."""
    if project.get("mode") == "arabic-mixed":
        return _run_arabic_pipeline(project, out_dir)
    if project.get("mode") == "urdu-mixed":
        return _run_urdu_mixed_pipeline(project, out_dir)
    os.makedirs(out_dir, exist_ok=True)
    slug = project["slug"]
    max_cells = int(project.get("max_cells", 40))
    ncfg = project.get("normalizer") or {}

    # ---- assemble blocks in canonical order --------------------------------
    blocks = [("index", build_index_lines(project["index"]))]
    if project.get("title_page"):
        blocks.append(("title", list(project["title_page"])))
    for p in sorted(project["pages"], key=lambda x: x["book_page"]):
        blocks.append((f"book-{p['book_page']}", list(p["lines"])))
    if project.get("back_cover"):
        blocks.append(("back", list(project["back_cover"])))

    # ---- normalize ----------------------------------------------------------
    logs = []
    norm_blocks = []
    for name, lines in blocks:
        nl, lg = nz.normalize_lines(lines, ncfg)
        logs.append(lg)
        norm_blocks.append((name, nl))
    norm_log = _merge_logs(logs)

    # ---- wrap + encode ------------------------------------------------------
    brf_lines = []
    overflows = []
    page_spans = {}   # block name -> {roman_wrapped, brf_wrapped}
    for bi, (name, lines) in enumerate(norm_blocks):
        if bi:
            brf_lines.append("\f")
        rwrap, ewrap = [], []
        for li, line in enumerate(lines):
            try:
                r, e = be.wrap_line_full(line, max_cells)
            except be.SingleTokenOverflow as ex:
                overflows.append({"block": name, "line_index": li,
                                  "token": ex.token, "cells": ex.cells})
                r, e = [line], [be.encode_line(line)]
            rwrap.extend(r)
            ewrap.extend(e)
        page_spans[name] = {"roman": rwrap, "brf": ewrap}
        brf_lines.extend(ewrap)
    brf_text = "\n".join(brf_lines) + "\n"
    assert all(ord(c) < 128 for c in brf_text), "non-ASCII in BRF output"

    brf_path = os.path.join(out_dir, f"{slug}-FULL.brf")
    with open(brf_path, "w", encoding="ascii", newline="\n") as f:
        f.write(brf_text)

    # ---- roman text (line-faithful, unwrapped) ------------------------------
    roman_lines = []
    for bi, (_name, lines) in enumerate(norm_blocks):
        if bi:
            roman_lines.append(PAGE_BREAK_MARKER)
        roman_lines.extend(lines)
    roman_text = "\n".join(roman_lines) + "\n"
    roman_path = os.path.join(out_dir, f"{slug}-roman.txt")
    with open(roman_path, "w", encoding="utf-8", newline="\n") as f:
        f.write(roman_text)

    # ---- flagged readings CSV ------------------------------------------------
    csv_path = os.path.join(out_dir, f"{slug}-flagged-readings.csv")
    with open(csv_path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["book_page", "line", "word_or_span", "chosen_reading",
                    "reason", "status"])
        for fl in project.get("flagged", []):
            w.writerow([fl.get("book_page", ""), fl.get("line", ""),
                        fl.get("word", ""), fl.get("chosen", ""),
                        fl.get("reason", ""), fl.get("status", "OPEN")])

    # ---- audits ---------------------------------------------------------------
    pages_by_book = {int(name.split("-", 1)[1]): lines
                     for name, lines in norm_blocks if name.startswith("book-")}
    content = sorted(project["pages"], key=lambda x: x["book_page"])
    chunks = []
    if content:
        idxs = sorted({0, len(content) // 4, len(content) // 2,
                       3 * len(content) // 4, len(content) - 1})
        for i in idxs:
            bp = content[i]["book_page"]
            span = page_spans[f"book-{bp}"]
            chunks.append({"book_page": bp,
                           "roman_text": "\n".join(span["roman"]),
                           "brf_text": "\n".join(span["brf"])})
    ctx = {
        "brf_lines": brf_lines, "max_cells": max_cells,
        "pages_by_book": pages_by_book, "index_entries": project["index"],
        "chunks": chunks, "verified_sample": load_verified_sample(),
        "coverage_pages": [{"book_page": p["book_page"],
                            "line_count": len(p["lines"])} for p in content],
        "brf_path": brf_path,
    }
    audit_result = qa.run_all_audits(ctx)

    stats = {
        "roman_lines": len(roman_lines),
        "roman_chars": sum(len(l) for l in roman_lines),
        "brf_lines": len(brf_lines),
        "brf_bytes": len(brf_text.encode("ascii")),
        "book_pages": len(content),
        "index_entries": len(project["index"]),
        "flagged_readings": len(project.get("flagged", [])),
        "single_token_overflows": overflows,
    }

    # ---- report ---------------------------------------------------------------
    report_path = os.path.join(out_dir, f"{slug}-Conversion-Report.html")
    with open(report_path, "w", encoding="utf-8") as f:
        f.write(generate_report(project, stats, norm_log, audit_result))

    result = {
        "slug": slug, "stats": stats, "normalization_log": norm_log,
        "audits": audit_result, "passed_all": audit_result["passed_all"],
        "files": {"brf": brf_path, "roman": roman_path, "flagged_csv": csv_path,
                  "report": report_path},
    }
    with open(os.path.join(out_dir, "last_audit.json"), "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=1, default=str)
    return result


# ---------------------------------------------------------------------------
# Arabic-mixed mode (Arabic book, Arabic braille; Urdu glosses in Roman)
# ---------------------------------------------------------------------------

def _arabic_index_segments(index_entries):
    """Fehrist for arabic-mixed mode: a Roman header line, then one mixed
    line per entry: ⟦sabak N⟧ <arabic heading> ⟦page P⟧."""
    blocks = [[("fehrist", "roman")]]
    for e in index_entries:
        blocks.append([(f"sabak {e['sabak']}", "roman"),
                       (e["heading"], "ar"),
                       (f"page {e['book_page']}", "roman")])
    return blocks


_WESTERN_TO_ARABIC_INDIC = str.maketrans("0123456789", "٠١٢٣٤٥٦٧٨٩")


def _arabic_audits(project, brf_lines, brf_path, blocks, page_spans,
                   line_checks, max_cells):
    """The 6 audits, adapted to arabic-mixed mode (same ids/shapes as the
    Roman path so the report and UI render identically)."""
    audits = [qa.audit_line_width(brf_lines, max_cells)]

    # Audit 2: index headings found on their declared book pages, comparing
    # against the pages' source lines with the ⟦ ⟧ markers stripped.
    plain_pages = {}
    for name, lines in blocks:
        if name.startswith("book-"):
            plain_pages[int(name.split("-", 1)[1])] = [
                " ".join(t for t, _l in segs) for segs in lines]
    entries = []
    found = 0
    for e in project["index"]:
        hit = None
        for ln in plain_pages.get(e["book_page"], []):
            if ln == e["heading"] or ln.startswith(e["heading"] + " "):
                hit = ln
                break
        found += 1 if hit else 0
        entries.append({"sabak": e.get("sabak"), "heading": e["heading"],
                        "book_page": e["book_page"], "found": bool(hit),
                        "matched_line": hit})
    audits.append({"id": 2, "name": "Index Accuracy Audit",
                   "passed": found == len(project["index"]),
                   "details": {"verified": f"{found}/{len(project['index'])}",
                               "entries": entries}})

    # Audit 3: back-translation — for every source line, (a) the BRF words
    # actually written must equal the whole-segment encodings, and (b) every
    # segment must round-trip through its own table. Western digits reading
    # back as Arabic-Indic digits are annotated, not failed.
    per_page = {}
    total_known = 0
    lines_checked = 0
    all_ok = True
    for chk in line_checks:
        segs = [(t.replace(ae.TATWEEL, ""), l) for t, l in chk["segments"]]
        if not segs:
            continue
        lines_checked += 1
        diffs = []
        expected = ae.encode_segments(segs).split(" ")
        if expected != chk["brf_words"]:
            diffs.append({"kind": "wrap_encoding_mismatch",
                          "expected": expected, "actual": chk["brf_words"]})
        for text, lang in segs:
            enc = (ae.encode_arabic(text) if lang == "ar"
                   else ae.encode_roman(text))
            back = (ae.back_translate_arabic(enc) if lang == "ar"
                    else ae.back_translate_roman(enc))
            if back == text:
                continue
            if (lang == "ar" and text.translate(
                    _WESTERN_TO_ARABIC_INDIC) == back):
                total_known += 1
                continue
            diffs.append({"kind": "roundtrip", "segment": text,
                          "back": back})
        page = chk["block"]
        agg = per_page.setdefault(page, {"book_page": page, "diff_count": 0,
                                         "diffs": []})
        agg["diff_count"] += len(diffs)
        agg["diffs"].extend(diffs[:5])
        all_ok = all_ok and not diffs
    audits.append({"id": 3, "name": "Back-Translation Audit",
                   "passed": all_ok and lines_checked >= 1,
                   "details": {"chunks_checked": lines_checked,
                               "known_convention_annotations": total_known,
                               "chunks": list(per_page.values())}})

    # Audit 4: arabic table self-check + verified-sample reproduction.
    self_check = ae.verify_arabic_tables()
    audits.append({"id": 4, "name": "Encoder Self-Check & Reproducibility Audit",
                   "passed": bool(self_check["passed"]),
                   "details": {"self_check": self_check,
                               "sample_reproduction": {
                                   "attempted": True,
                                   "byte_for_byte": bool(
                                       self_check["sample_reproduction_ok"])}}})

    # Audit 5: coverage (shared implementation).
    content = sorted(project["pages"], key=lambda x: x["book_page"])
    audits.append(qa.audit_coverage(
        [{"book_page": p["book_page"], "line_count": len(p["lines"])}
         for p in content]))

    # Audit 6: independent final re-open.
    raw = open(brf_path, "rb").read()
    try:
        text = raw.decode("ascii")
        ascii_ok = True
    except UnicodeDecodeError:
        text = raw.decode("ascii", "replace")
        ascii_ok = False
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines = lines[:-1]
    content_lines = [l for l in lines if l != "\f"]
    max_len = max((len(l) for l in content_lines), default=0)
    first_decoded = (ae.back_translate_roman(content_lines[0])
                     if content_lines else "")
    fehrist_first = first_decoded.strip() == "fehrist"
    sabak_seen = any(l.startswith("SABAK ") for l in content_lines)
    audits.append({"id": 6, "name": "Independent Final Re-Open Check",
                   "passed": bool(ascii_ok and max_len <= max_cells
                                  and fehrist_first and sabak_seen),
                   "details": {"file": str(brf_path), "size_bytes": len(raw),
                               "total_lines": len(lines),
                               "max_line_length": max_len,
                               "pure_ascii": ascii_ok,
                               "decode_engine": "liblouis (segment-wise)",
                               "fehrist_is_first": fehrist_first,
                               "sabak_lines_seen": sabak_seen,
                               "first_lines_decoded": [first_decoded]}})
    return {"audits": audits,
            "passed_all": all(a["passed"] for a in audits),
            "passed_count": sum(1 for a in audits if a["passed"])}


def _run_arabic_pipeline(project, out_dir):
    """Arabic-mixed pipeline: fehrist -> title -> book pages -> back cover,
    each source line parsed into Arabic/Roman segments (⟦ ⟧ convention),
    wrapped on encoded cells, encoded segment-wise, audited, exported.
    Tatweel is stripped and LOGGED (it mis-encodes as sukoon); any other
    unsupported Arabic character aborts the run loudly — never guessed."""
    os.makedirs(out_dir, exist_ok=True)
    slug = project["slug"]
    max_cells = int(project.get("max_cells", 40))
    if not ae.arabic_tables_available():
        raise RuntimeError("liblouis arabic table ar-ar-g1.utb is not "
                           "available on this machine")

    # ---- assemble blocks as segment lists ----------------------------------
    blocks = [("index", _arabic_index_segments(project["index"]))]
    if project.get("title_page"):
        blocks.append(("title", [ae.parse_mixed_line(l)
                                 for l in project["title_page"]]))
    for p in sorted(project["pages"], key=lambda x: x["book_page"]):
        blocks.append((f"book-{p['book_page']}",
                       [ae.parse_mixed_line(l) for l in p["lines"]]))
    if project.get("back_cover"):
        blocks.append(("back", [ae.parse_mixed_line(l)
                                for l in project["back_cover"]]))

    # ---- pre-scan: unsupported characters abort; tatweel is logged ---------
    problems = []
    tatweel_count = 0
    warn_kinds = {}
    for name, lines in blocks:
        for li, segs in enumerate(lines):
            for text, lang in segs:
                if lang != "ar":
                    continue
                tatweel_count += text.count(ae.TATWEEL)
                for p in ae.find_unsupported(text):
                    problems.append({"block": name, "line_index": li, **p})
                for w in ae.warnings_for(text):
                    if w["kind"] not in ("unsupported_character", "tatweel"):
                        warn_kinds[w["kind"]] = warn_kinds.get(w["kind"], 0) + 1
    if problems:
        raise ae.UnsupportedArabicError(problems)
    norm_log = {"counts": {}, "examples": {}}
    if tatweel_count:
        norm_log["counts"]["tatweel_stripped"] = tatweel_count
        norm_log["examples"]["tatweel_stripped"] = [
            "tatweel (kashida) is a print stretch, not a letter; it "
            "mis-encodes as sukoon cells, so it is removed before encoding"]
    for k, v in warn_kinds.items():
        norm_log["counts"][f"arabic_warning_{k}"] = v

    # ---- wrap + encode -------------------------------------------------------
    brf_lines = []
    overflows = []
    page_spans = {}
    line_checks = []
    for bi, (name, lines) in enumerate(blocks):
        if bi:
            brf_lines.append("\f")
        marked_wrapped, brf_wrapped = [], []
        for li, segs in enumerate(lines):
            try:
                m, e = ae.wrap_mixed_segments(segs, max_cells,
                                              strip_tatweel=True)
            except be.SingleTokenOverflow as ex:
                overflows.append({"block": name, "line_index": li,
                                  "token": ex.token, "cells": ex.cells})
                m = [ae.format_mixed_line(segs)]
                e = [ae.encode_segments(segs, strip_tatweel=True)]
            marked_wrapped.extend(m)
            brf_wrapped.extend(e)
            line_checks.append({
                "block": name, "segments": segs,
                "brf_words": [] if e == [""] else " ".join(e).split(" ")})
        page_spans[name] = {"roman": marked_wrapped, "brf": brf_wrapped}
        brf_lines.extend(brf_wrapped)
    brf_text = "\n".join(brf_lines) + "\n"
    assert all(ord(c) < 128 for c in brf_text), "non-ASCII in BRF output"
    brf_path = os.path.join(out_dir, f"{slug}-FULL.brf")
    with open(brf_path, "w", encoding="ascii", newline="\n") as f:
        f.write(brf_text)

    # ---- source text (line-faithful, markers visible) ------------------------
    src_lines = []
    for bi, (_name, lines) in enumerate(blocks):
        if bi:
            src_lines.append(PAGE_BREAK_MARKER)
        src_lines.extend(ae.format_mixed_line(segs) for segs in lines)
    src_text = "\n".join(src_lines) + "\n"
    roman_path = os.path.join(out_dir, f"{slug}-roman.txt")
    with open(roman_path, "w", encoding="utf-8", newline="\n") as f:
        f.write(src_text)

    # ---- flagged readings CSV (same bundle shape as the Roman path) ----------
    csv_path = os.path.join(out_dir, f"{slug}-flagged-readings.csv")
    with open(csv_path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["book_page", "line", "word_or_span", "chosen_reading",
                    "reason", "status"])
        for fl in project.get("flagged", []):
            w.writerow([fl.get("book_page", ""), fl.get("line", ""),
                        fl.get("word", ""), fl.get("chosen", ""),
                        fl.get("reason", ""), fl.get("status", "OPEN")])

    # ---- audits ----------------------------------------------------------------
    audit_result = _arabic_audits(project, brf_lines, brf_path, blocks,
                                  page_spans, line_checks, max_cells)
    content = sorted(project["pages"], key=lambda x: x["book_page"])
    stats = {
        "roman_lines": len(src_lines),
        "roman_chars": sum(len(l) for l in src_lines),
        "brf_lines": len(brf_lines),
        "brf_bytes": len(brf_text.encode("ascii")),
        "book_pages": len(content),
        "index_entries": len(project["index"]),
        "flagged_readings": len(project.get("flagged", [])),
        "single_token_overflows": overflows,
    }
    report_path = os.path.join(out_dir, f"{slug}-Conversion-Report.html")
    with open(report_path, "w", encoding="utf-8") as f:
        f.write(generate_report(project, stats, norm_log, audit_result))
    result = {
        "slug": slug, "mode": "arabic-mixed", "stats": stats,
        "normalization_log": norm_log, "audits": audit_result,
        "passed_all": audit_result["passed_all"],
        "files": {"brf": brf_path, "roman": roman_path,
                  "flagged_csv": csv_path, "report": report_path},
    }
    with open(os.path.join(out_dir, "last_audit.json"), "w",
              encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=1, default=str)
    return result


# ---------------------------------------------------------------------------
# Urdu-mixed mode (Urdu book in the reader's Part-2 style: Urdu in Roman
# braille, Arabic words/paradigms in Arabic braille — inverse markers:
# ⟦ ⟧ wraps ARABIC, everything outside is Roman Urdu)
# ---------------------------------------------------------------------------

def _urdu_mixed_index_audit(project, blocks):
    """Audit 2 for urdu-mixed: fehrist headings are Roman; a heading counts
    as found when a line on its declared book page, with the ⟦Arabic⟧
    segments removed, equals the heading or starts with it."""
    plain_pages = {}
    for name, lines in blocks:
        if name.startswith("book-"):
            plain = []
            for segs in lines:
                plain.append(" ".join(t for t, l in segs if l == "roman"))
            plain_pages[int(name.split("-", 1)[1])] = plain
    entries = []
    found = 0
    for e in project["index"]:
        hit = None
        for ln in plain_pages.get(e["book_page"], []):
            if ln == e["heading"] or ln.startswith(e["heading"] + " "):
                hit = ln
                break
        found += 1 if hit else 0
        entries.append({"sabak": e.get("sabak"), "heading": e["heading"],
                        "book_page": e["book_page"], "found": bool(hit),
                        "matched_line": hit})
    return {"id": 2, "name": "Index Accuracy Audit",
            "passed": found == len(project["index"]),
            "details": {"verified": f"{found}/{len(project['index'])}",
                        "entries": entries}}


def _urdu_mixed_back_translation_audit(line_checks):
    """Audit 3 for urdu-mixed: EVERY logical line is decoded segment-wise
    (Roman via en-us-g1, Arabic via ar-ar-g1) and compared with its source.
    Segment round-trips are batched over unique segments; the BRF words
    actually written must equal the whole-segment encodings. Known grade-1
    conventions ('()' dots-2356, verse ornament, western digits inside an
    Arabic segment reading back as Arabic-Indic digits) are annotated,
    never failed."""
    # ---- gather unique segments -------------------------------------------
    uniq_ar, uniq_ro = [], []
    seen_ar, seen_ro = set(), set()
    for chk in line_checks:
        for text, lang in chk["segments"]:
            text = text.replace(ae.TATWEEL, "")
            if not text:
                continue
            if lang == "ar" and text not in seen_ar:
                seen_ar.add(text)
                uniq_ar.append(text)
            elif lang == "roman" and text not in seen_ro:
                seen_ro.add(text)
                uniq_ro.append(text)
    ar_enc = {}
    ar_back = {}
    if uniq_ar:
        encs = ae.encode_arabic_lines(uniq_ar)
        backs = ae.back_translate_arabic("\n".join(encs)).split("\n")
        for t, e, b in zip(uniq_ar, encs, backs):
            ar_enc[t] = e
            ar_back[t] = b
    ro_enc = {t: be.encode_line(t) for t in uniq_ro}
    ro_back = {}
    if uniq_ro:
        backs = be._lou("\n".join(ro_enc[t] for t in uniq_ro) + "\n",
                        backward=True)
        back_lines = backs[:-1].split("\n") if backs.endswith("\n") \
            else backs.split("\n")
        if len(back_lines) == len(uniq_ro):
            ro_back = dict(zip(uniq_ro, back_lines))
        else:  # fall back to per-segment calls if the batch shape surprises
            ro_back = {t: be.back_translate(ro_enc[t]) for t in uniq_ro}

    def classify(src_tok, back_tok):
        note = be._classify_pair(src_tok, back_tok)
        if note:
            return note
        if src_tok.translate(_WESTERN_TO_ARABIC_INDIC) == back_tok:
            return "western digits in an arabic segment read back as " \
                   "arabic-indic digits; cells identical"
        if src_tok == "\u2741":
            return "verse ornament has no braille equivalent; " \
                   "asterisk cells used"
        if "∷" in back_tok and "ْل" in src_tok:
            return "liblouis back-translation emits a placeholder for " \
                   "the sukoon+lam cell pair (the '3L' sequence written " \
                   "when a sukoon precedes lam); the forward cells are " \
                   "the standard ar-ar-g1 cells (the file itself is " \
                   "produced by the forward table only)"
        if src_tok and back_tok and len(src_tok) == len(back_tok):
            diffs = [(s, b) for s, b in zip(src_tok, back_tok) if s != b]
            if diffs and all(s in "()" and b in "()" for s, b in diffs):
                return "parentheses share one dots-2356 cell in " \
                       "grade-1 braille"
            if diffs and not any(c.isdigit() for c in src_tok) and \
                    all(s == "." and b == "4" for s, b in diffs):
                return "liblouis back-translation reads the period cell " \
                       "as digit 4 inside abbreviations; the forward " \
                       "cells are the standard ones"
        return None

    total = exact = annotated = 0
    known = 0
    real = []
    per_block = {}
    for chk in line_checks:
        segs = [(t.replace(ae.TATWEEL, ""), l) for t, l in chk["segments"]]
        segs = [(t, l) for t, l in segs if t]
        if not segs:
            continue
        total += 1
        # (a) written BRF words == whole-segment encodings
        expected_words = []
        for t, l in segs:
            expected_words.extend(
                (ar_enc[t] if l == "ar" else ro_enc[t]).split(" "))
        line_real = []
        line_known = 0
        if expected_words != chk["brf_words"]:
            line_real.append({"kind": "wrap_encoding_mismatch",
                              "source": " ".join(t for t, _l in segs),
                              "back": "written brf words differ from the "
                                      "whole-segment encodings"})
        # (b) every segment round-trips through its own table
        for t, l in segs:
            back = ar_back[t] if l == "ar" else ro_back[t]
            if back == t:
                continue
            s_toks, b_toks = t.split(" "), back.split(" ")
            if len(s_toks) == len(b_toks):
                for s, b in zip(s_toks, b_toks):
                    if s == b:
                        continue
                    if classify(s, b):
                        line_known += 1
                    else:
                        line_real.append({"kind": "roundtrip",
                                          "source": s, "back": b,
                                          "segment": t})
            else:
                line_real.append({"kind": "roundtrip", "source": t,
                                  "back": back})
        known += line_known
        agg = per_block.setdefault(
            chk["block"], {"book_page": chk["block"], "diff_count": 0,
                           "diffs": []})
        agg["diff_count"] += len(line_real)
        agg["diffs"].extend(line_real[:3])
        if line_real:
            real.append({"block": chk["block"],
                         "line_index": chk["line_index"],
                         "diffs": line_real[:6]})
        elif line_known:
            annotated += 1
        else:
            exact += 1
    return {"id": 3, "name": "Back-Translation Audit",
            "passed": not real and total >= 1,
            "details": {
                "chunks_checked": total,
                "lines_exact": exact,
                "lines_exact_or_annotated": exact + annotated,
                "exact_match_rate": (exact / total) if total else 0,
                "known_convention_annotations": known,
                "real_diff_lines": len(real),
                "real_diffs": real[:30],
                "chunks": list(per_block.values())}}


def _run_urdu_mixed_pipeline(project, out_dir):
    """Urdu-mixed pipeline (Part-2 style): fehrist (Roman) -> title -> book
    pages -> back cover. Source lines use the inverse marker convention
    (⟦ ⟧ = Arabic, outside = Roman Urdu), parsed with
    ae.parse_urdu_mixed_line. Roman segments encode with the proven codec,
    Arabic segments with ar-ar-g1; wrapping is cell-exact on the encoded
    words; the six audits are adapted to the mixed source (audit 5 also
    requires each page's logical line count to equal the verified Roman
    base count in project["base_line_counts"])."""
    os.makedirs(out_dir, exist_ok=True)
    slug = project["slug"]
    max_cells = int(project.get("max_cells", 40))
    if not ae.arabic_tables_available():
        raise RuntimeError("liblouis arabic table ar-ar-g1.utb is not "
                           "available on this machine")

    # ---- assemble blocks as segment lists ----------------------------------
    blocks = [("index", [ae.parse_urdu_mixed_line(l)
                         for l in build_index_lines(project["index"])])]
    if project.get("title_page"):
        blocks.append(("title", [ae.parse_urdu_mixed_line(l)
                                 for l in project["title_page"]]))
    for p in sorted(project["pages"], key=lambda x: x["book_page"]):
        blocks.append((f"book-{p['book_page']}",
                       [ae.parse_urdu_mixed_line(l) for l in p["lines"]]))
    if project.get("back_cover"):
        blocks.append(("back", [ae.parse_urdu_mixed_line(l)
                                for l in project["back_cover"]]))

    # ---- pre-scan: unsupported Arabic characters abort loudly --------------
    problems = []
    tatweel_count = 0
    for name, lines in blocks:
        for li, segs in enumerate(lines):
            for text, lang in segs:
                if lang != "ar":
                    continue
                tatweel_count += text.count(ae.TATWEEL)
                for p in ae.find_unsupported(text):
                    problems.append({"block": name, "line_index": li, **p})
    if problems:
        raise ae.UnsupportedArabicError(problems)
    norm_log = {"counts": {}, "examples": {}}
    if tatweel_count:
        norm_log["counts"]["tatweel_stripped"] = tatweel_count
        norm_log["examples"]["tatweel_stripped"] = [
            "tatweel (kashida) is a print stretch, not a letter; it "
            "mis-encodes as sukoon cells, so it is removed before encoding"]

    # ---- wrap + encode -------------------------------------------------------
    brf_lines = []
    overflows = []
    page_spans = {}
    line_checks = []
    for bi, (name, lines) in enumerate(blocks):
        if bi:
            brf_lines.append("\f")
        brf_wrapped = []
        for li, segs in enumerate(lines):
            try:
                _m, e = ae.wrap_mixed_segments(segs, max_cells,
                                               strip_tatweel=True)
            except be.SingleTokenOverflow as ex:
                overflows.append({"block": name, "line_index": li,
                                  "token": ex.token, "cells": ex.cells})
                e = [ae.encode_segments(segs, strip_tatweel=True)]
            brf_wrapped.extend(e)
            line_checks.append({
                "block": name, "line_index": li, "segments": segs,
                "brf_words": [] if e == [""] else " ".join(e).split(" ")})
        page_spans[name] = {"brf": brf_wrapped}
        brf_lines.extend(brf_wrapped)
    brf_text = "\n".join(brf_lines) + "\n"
    assert all(ord(c) < 128 for c in brf_text), "non-ASCII in BRF output"
    brf_path = os.path.join(out_dir, f"{slug}-FULL.brf")
    with open(brf_path, "w", encoding="ascii", newline="\n") as f:
        f.write(brf_text)

    # ---- source text (line-faithful, markers visible) ------------------------
    src_lines = []
    for bi, (_name, lines) in enumerate(blocks):
        if bi:
            src_lines.append(PAGE_BREAK_MARKER)
        src_lines.extend(ae.format_urdu_mixed_line(segs) for segs in lines)
    src_text = "\n".join(src_lines) + "\n"
    roman_path = os.path.join(out_dir, f"{slug}-roman.txt")
    with open(roman_path, "w", encoding="utf-8", newline="\n") as f:
        f.write(src_text)

    # ---- flagged readings CSV --------------------------------------------------
    csv_path = os.path.join(out_dir, f"{slug}-flagged-readings.csv")
    with open(csv_path, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["book_page", "line", "word_or_span", "chosen_reading",
                    "reason", "status"])
        for fl in project.get("flagged", []):
            w.writerow([fl.get("book_page", ""), fl.get("line", ""),
                        fl.get("word", ""), fl.get("chosen", ""),
                        fl.get("reason", ""), fl.get("status", "OPEN")])

    # ---- audits ------------------------------------------------------------------
    audits = [qa.audit_line_width(brf_lines, max_cells),
              _urdu_mixed_index_audit(project, blocks),
              _urdu_mixed_back_translation_audit(line_checks)]
    roman_audit4 = qa.audit_encoder(load_verified_sample())
    arabic_self = ae.verify_arabic_tables()
    audits.append({
        "id": 4, "name": "Encoder Self-Check & Reproducibility Audit",
        "passed": bool(roman_audit4["passed"] and arabic_self["passed"]),
        "details": {
            "self_check": {
                "passed": bool(roman_audit4["details"]["self_check"]
                               ["passed"] and arabic_self["passed"]),
                "roman": roman_audit4["details"]["self_check"],
                "arabic": arabic_self},
            "sample_reproduction":
                roman_audit4["details"]["sample_reproduction"]}})
    content = sorted(project["pages"], key=lambda x: x["book_page"])
    coverage = qa.audit_coverage(
        [{"book_page": p["book_page"], "line_count": len(p["lines"])}
         for p in content])
    base_counts = {int(k): v for k, v in
                   (project.get("base_line_counts") or {}).items()}
    mismatches = []
    if base_counts:
        for p in content:
            want = base_counts.get(p["book_page"])
            if want is not None and want != len(p["lines"]):
                mismatches.append({"book_page": p["book_page"],
                                   "base_lines": want,
                                   "mixed_lines": len(p["lines"])})
    coverage["details"]["base_line_count_mismatches"] = mismatches
    coverage["passed"] = coverage["passed"] and not mismatches
    audits.append(coverage)
    audits.append(qa.audit_final_reopen(brf_path, max_cells))
    audit_result = {"audits": audits,
                    "passed_all": all(a["passed"] for a in audits),
                    "passed_count": sum(1 for a in audits if a["passed"])}

    stats = {
        "roman_lines": len(src_lines),
        "roman_chars": sum(len(l) for l in src_lines),
        "brf_lines": len(brf_lines),
        "brf_bytes": len(brf_text.encode("ascii")),
        "book_pages": len(content),
        "index_entries": len(project["index"]),
        "flagged_readings": len(project.get("flagged", [])),
        "single_token_overflows": overflows,
    }
    report_path = os.path.join(out_dir, f"{slug}-Conversion-Report.html")
    with open(report_path, "w", encoding="utf-8") as f:
        f.write(generate_report(project, stats, norm_log, audit_result))
    result = {
        "slug": slug, "mode": "urdu-mixed", "stats": stats,
        "normalization_log": norm_log, "audits": audit_result,
        "passed_all": audit_result["passed_all"],
        "files": {"brf": brf_path, "roman": roman_path,
                  "flagged_csv": csv_path, "report": report_path},
    }
    with open(os.path.join(out_dir, "last_audit.json"), "w",
              encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=1, default=str)
    return result


# ---------------------------------------------------------------------------
# Conversion report (mirrors the Asan Sarf report structure)
# ---------------------------------------------------------------------------

def _audit_rows(audit_result):
    rows = []
    for a in audit_result["audits"]:
        d = a["details"]
        if a["id"] == 1:
            summary = (f"lines over limit: {d['lines_over_limit']}; max observed: "
                       f"{d['max_line_length_observed']} cells; single-token "
                       f"overflows: {d['single_token_overflows']}")
        elif a["id"] == 2:
            summary = f"index entries verified in text: {d['verified']}"
        elif a["id"] == 3:
            summary = (f"chunks back-translated: {d['chunks_checked']}; known "
                       f"braille-convention annotations: "
                       f"{d['known_convention_annotations']}; real diffs: "
                       f"{sum(c['diff_count'] for c in d['chunks'])}")
        elif a["id"] == 4:
            repro = d["sample_reproduction"]
            summary = (f"table self-check passed: {d['self_check']['passed']}; "
                       f"verified sample reproduced byte-for-byte: "
                       f"{repro.get('byte_for_byte')}")
        elif a["id"] == 5:
            summary = (f"book pages present: {d['book_pages_present']} "
                       f"(range {d['range']}); missing: {d['missing_pages']}")
        else:
            summary = (f"size: {d['size_bytes']} bytes; lines: {d['total_lines']}; "
                       f"max line: {d['max_line_length']}; pure ASCII: "
                       f"{d['pure_ascii']}; fehrist first: {d['fehrist_is_first']}")
        rows.append(f"<tr><td>{a['id']}. {html.escape(a['name'])}</td>"
                    f"<td><b>{'PASS' if a['passed'] else 'FAIL'}</b></td>"
                    f"<td>{html.escape(summary)}</td></tr>")
    return "\n".join(rows)


_URDU_MIXED_PARA = (
    "<p>The book exists only as a scanned, image-only PDF with no text "
    "layer. It is an Urdu book with heavy Arabic content (morphology "
    "paradigms and examples), and it was converted in the mixed style of "
    "the reader's existing Part 2 file: the Urdu text is transliterated "
    "into plain Roman Urdu and encoded with the English grade-1 table "
    "(en-us-g1.ctb + en-us-brf.dis), while every Arabic word, paradigm "
    "form and Arabic quotation was restored to its printed Arabic script "
    "(marked with ⟦ ⟧ in the source text) and encoded with the Arabic "
    "grade-1 table (ar-ar-g1.utb) through the same display table, inside "
    "the same file. Fully voweled Arabic (harakat, shadda, tanween) "
    "round-trips exactly through ar-ar-g1; characters the table cannot "
    "encode (e.g. the Quranic dagger alef U+0670) were resolved by the "
    "documented rule (full alef) and flagged, never guessed. "
    "Requirements enforced: (1) Urdu in Roman Urdu only, Arabic in Arabic "
    "braille; (2) content and line order exactly as printed — the only "
    "permitted structural change is braille-cell word wrapping; (3) every "
    "braille line at most the configured cell limit, measured on the "
    "encoded cells, not raw characters; (4) an index (fehrist) at the "
    "very beginning mapping every lesson to its starting book page; "
    "(5) no silent guessing — every uncertain reading is flagged, never "
    "invented.</p>")


def generate_report(project, stats, norm_log, audit_result):
    arabic_mode = project.get("mode") == "arabic-mixed"
    idx_rows = []
    verified = {e["sabak"]: e["found"] for e in
                audit_result["audits"][1]["details"]["entries"]}
    for e in project["index"]:
        idx_rows.append(
            f"<tr><td>{e['sabak']}</td><td>{html.escape(e['heading'])}</td>"
            f"<td>{e['book_page']}</td>"
            f"<td>{'verified' if verified.get(e['sabak']) else 'NOT FOUND'}</td></tr>")
    norm_rows = "".join(
        f"<tr><td>{html.escape(k)}</td><td>{v}</td></tr>"
        for k, v in sorted(norm_log.get("counts", {}).items())) or \
        "<tr><td colspan='2'>no normalizations were needed</td></tr>"
    flag_rows = "".join(
        f"<tr><td>{fl.get('book_page','')}</td><td>{html.escape(str(fl.get('word','')))}</td>"
        f"<td>{html.escape(str(fl.get('chosen','')))}</td>"
        f"<td>{html.escape(str(fl.get('reason','')))}</td></tr>"
        for fl in project.get("flagged", [])) or \
        "<tr><td colspan='4'>no flagged readings recorded</td></tr>"
    esc = html.escape
    return f"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<title>{esc(project['title'])} - Braille Conversion Report</title>
<style>
@page {{ size: A4; margin: 18mm 16mm; }}
body {{ font-family: 'DejaVu Sans', sans-serif; color: #1a1a1a; font-size: 10.5pt; line-height: 1.55; }}
h1 {{ font-size: 18pt; text-align: center; color: #14532d; margin-bottom: 1mm; }}
.sub {{ text-align: center; color: #444; margin-bottom: 6mm; }}
h2 {{ font-size: 12.5pt; color: #14532d; border-bottom: 1.2pt solid #14532d; padding-bottom: 1mm; margin: 6mm 0 2.5mm; }}
table {{ width: 100%; border-collapse: collapse; margin: 2mm 0 3mm; font-size: 10pt; }}
th {{ background: #e7e5e4; padding: 1.4mm 2mm; border: 0.5pt solid #a8a29e; text-align: left; }}
td {{ border: 0.5pt solid #a8a29e; padding: 1.2mm 2mm; vertical-align: top; }}
p {{ text-align: justify; }}
.pass {{ color: #14532d; }} .fail {{ color: #b91c1c; }}
</style></head><body>
<h1>Braille Book Conversion - Detailed Work Report</h1>
<div class="sub">Conversion of <i>{esc(project['title'])}</i> ({'Arabic, with Roman Urdu glosses' if arabic_mode else 'Urdu'}) into BRF format for the
HumanWare Brailliant BI 40X braille display - generated by BrailleForge</div>

<h2>1. Background and Requirements</h2>
{'<p>The book exists only as a scanned, image-only PDF with no text layer. It is an Arabic book, so it was encoded in Arabic braille itself via the liblouis Arabic grade-1 table (ar-ar-g1.utb + en-us-brf.dis); wherever the book prints an Urdu word or an Urdu meaning, that portion was written in Roman Urdu (marked with ⟦ ⟧ in the source text) and encoded with the English grade-1 table, inside the same file. Fully voweled Arabic (harakat, shadda, tanween) round-trips exactly through ar-ar-g1; characters the table cannot encode (e.g. the Quranic dagger alef U+0670) abort the run and are flagged, never guessed. Requirements enforced: (1) Arabic in Arabic braille, Urdu glosses in Roman Urdu only; (2) content and line order exactly as printed - the only permitted structural changes are braille-cell word wrapping and the logged removal of tatweel (a print stretch that mis-encodes as sukoon); (3) every braille line at most ' + str(project['max_cells']) + ' cells, measured on the encoded cells, not raw characters; (4) an index (fehrist) at the very beginning mapping every lesson to its starting book page; (5) no silent guessing - every uncertain reading is flagged, never invented.</p>' if arabic_mode else (_URDU_MIXED_PARA if project.get("mode") == "urdu-mixed" else f'''<p>The book exists only as a scanned, image-only PDF with no text layer. The Brailliant
BI 40X does not reliably render Urdu script, so the text was transliterated into plain
Roman Urdu and encoded into North American Braille ASCII (.brf) via liblouis-verified
tables (en-us-g1.ctb + en-us-brf.dis). Requirements enforced: (1) Roman Urdu only, all
lowercase, no diacritics; (2) content and line order exactly as printed - the only
permitted structural change is braille-cell word wrapping; (3) every braille line at
most {project['max_cells']} cells, measured on the encoded cells, not raw characters;
(4) an index (fehrist) at the very beginning mapping every lesson to its starting book
page; (5) no silent guessing - every uncertain reading is flagged, never invented.</p>''')}

<h2>2. Source Material</h2>
<table>
<tr><th style="width:30%">Item</th><th>Detail</th></tr>
<tr><td>Book</td><td>{esc(project['title'])}</td></tr>
<tr><td>Author</td><td>{esc(project.get('author',''))}</td></tr>
<tr><td>Publisher</td><td>{esc(project.get('publisher',''))}</td></tr>
<tr><td>Book pages converted</td><td>{stats['book_pages']}</td></tr>
<tr><td>Target device</td><td>HumanWare Brailliant BI 40X ({project['max_cells']} cells)</td></tr>
</table>

<h2>3. Method and Normalization</h2>
<p>Pages were transcribed line by line from the scanned page images (transcription is
done by the operator/agent; BrailleForge does not invent text). Deterministic
normalization was then applied - representation fixes only, never wording. The complete
diff log for this run:</p>
<table><tr><th>Normalization rule</th><th>Occurrences</th></tr>{norm_rows}</table>

<h2>4. Full Conversion Stats</h2>
<table>
<tr><th style="width:40%">Measure</th><th>Value</th></tr>
<tr><td>Roman text</td><td>{stats['roman_lines']} lines, {stats['roman_chars']} characters</td></tr>
<tr><td>BRF output</td><td>{stats['brf_lines']} lines, {stats['brf_bytes']} bytes</td></tr>
<tr><td>Index entries</td><td>{stats['index_entries']}</td></tr>
<tr><td>Flagged readings</td><td>{stats['flagged_readings']}</td></tr>
<tr><td>Single-token overflows</td><td>{len(stats['single_token_overflows'])}</td></tr>
</table>

<h2>5. Index Included in the File (Fehrist)</h2>
<table><tr><th>Sabak</th><th>Section (as printed, in {'Arabic' if arabic_mode else 'Roman'})</th><th>Book page</th><th>Verified in text</th></tr>
{chr(10).join(idx_rows)}</table>

<h2>6. Quality Checks Performed (6 QA Audits)</h2>
<table><tr><th>Audit</th><th>Result</th><th>Details</th></tr>
{_audit_rows(audit_result)}</table>
<p><b>Overall: <span class="{'pass' if audit_result['passed_all'] else 'fail'}">
{'ALL 6 AUDITS PASSED' if audit_result['passed_all'] else 'QA FAILED - see audits above'}</span></b></p>

<h2>7. Known Limitations and Flagged Readings</h2>
<p>Nothing doubtful was silently guessed. {stats['flagged_readings']} reading(s) were
flagged during transcription and are listed below and in the flagged-readings CSV.
Known braille conventions (not errors): empty parentheses "()" share a single
dots-2356 cell in grade-1 braille, so back-translation renders them as "((" - this is
annotated as KNOWN_BRAILLE_CONVENTION in the back-translation audit. The Persian-verse
ornament has no braille equivalent and is encoded with asterisk cells.</p>
<table><tr><th>Book page</th><th>Word / span</th><th>Chosen reading</th><th>Reason</th></tr>
{flag_rows}</table>

<h2>8. Deliverables</h2>
<table><tr><th>File</th><th>Description</th></tr>
<tr><td>{esc(project['slug'])}-FULL.brf</td><td>Complete book: index + title page + book pages + back cover; max {project['max_cells']} cells per line</td></tr>
<tr><td>{esc(project['slug'])}-roman.txt</td><td>{'Complete line-faithful source text (unwrapped; Arabic with Roman Urdu glosses marked ⟦ ⟧), for checking against the print' if arabic_mode else ('Complete line-faithful mixed source text (unwrapped; Urdu in Roman, Arabic segments marked ⟦ ⟧), for checking against the print' if project.get('mode') == 'urdu-mixed' else 'Complete line-faithful Roman text (unwrapped), for checking against the print')}</td></tr>
<tr><td>{esc(project['slug'])}-flagged-readings.csv</td><td>Log of all flagged/uncertain readings</td></tr>
<tr><td>{esc(project['slug'])}-Conversion-Report.html</td><td>This report</td></tr>
</table>
</body></html>"""
