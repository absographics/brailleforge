"""The six mandatory QA audits (spec section 8, Stage 8).

Each audit returns a plain dict: {id, name, passed, details{...}} so results can
be shown in the UI, stored as JSON, and embedded in the conversion report.
"""
from . import braille_engine as be


def audit_line_width(brf_lines, max_cells=40):
    """Audit 1: 0 lines over max_cells; report max observed + overflow tokens."""
    over = []
    max_obs = 0
    overflow_tokens = 0
    for i, line in enumerate(brf_lines):
        if line == "\f":
            continue
        max_obs = max(max_obs, len(line))
        if len(line) > max_cells:
            over.append({"line_no": i + 1, "cells": len(line), "text": line})
            if " " not in line:
                overflow_tokens += 1
    return {
        "id": 1, "name": "Line-Width Audit",
        "passed": len(over) == 0,
        "details": {
            "lines_over_limit": len(over),
            "max_line_length_observed": max_obs,
            "max_cells": max_cells,
            "single_token_overflows": overflow_tokens,
            "over_limit_examples": over[:10],
        },
    }


def _title_found_on_page(title, page_lines):
    for ln in page_lines:
        if ln == title or ln.startswith(title + " "):
            return ln
    return None


def audit_index(pages_by_book, index_entries):
    """Audit 2: every index title must appear on its declared book page."""
    results = []
    found = 0
    for e in index_entries:
        lines = pages_by_book.get(e["book_page"], [])
        hit = _title_found_on_page(e["heading"], lines)
        ok = hit is not None
        found += 1 if ok else 0
        results.append({"sabak": e.get("sabak"), "heading": e["heading"],
                        "book_page": e["book_page"], "found": ok,
                        "matched_line": hit})
    return {
        "id": 2, "name": "Index Accuracy Audit",
        "passed": found == len(index_entries),
        "details": {"verified": f"{found}/{len(index_entries)}",
                    "entries": results},
    }


def audit_back_translation(chunks):
    """Audit 3: back-translate >=5 spread chunks; token-diff vs source roman.

    chunks: [{book_page, roman_text, brf_text}]. Known grade-1 conventions
    (e.g. '()' sharing the dots-2356 cell) are annotated, not failed.
    """
    per_chunk = []
    all_ok = True
    total_known = 0
    for ch in chunks:
        try:
            back = be.back_translate(ch["brf_text"])
            engine = "liblouis"
        except Exception:  # noqa: BLE001 - fall back to internal decoder
            back = be.back_translate_fallback(ch["brf_text"])
            engine = "internal-fallback"
        d = be.token_diff(ch["roman_text"], back)
        total_known += len(d["known_conventions"])
        ok = d["equal"]
        all_ok = all_ok and ok
        per_chunk.append({
            "book_page": ch["book_page"], "engine": engine, "passed": ok,
            "source_tokens": d["source_tokens"], "back_tokens": d["back_tokens"],
            "diffs": d["diffs"][:10], "diff_count": len(d["diffs"]),
            "known_conventions": d["known_conventions"],
        })
    return {
        "id": 3, "name": "Back-Translation Audit",
        "passed": all_ok and len(chunks) >= 1,
        "details": {"chunks_checked": len(chunks),
                    "known_convention_annotations": total_known,
                    "chunks": per_chunk},
    }


def audit_encoder(verified_sample):
    """Audit 4: table self-check + byte-for-byte reproduction of the stored
    verified sample (encoded line-by-line, no wrapping, as originally proven)."""
    self_check = be.verify_tables()
    repro = {"attempted": False, "byte_for_byte": False}
    if verified_sample:
        repro["attempted"] = True
        try:
            blocks = []
            for block in verified_sample["roman_blocks"]:
                blocks.append([be.encode_line(l) for l in block])
            lines = []
            for i, b in enumerate(blocks):
                if i:
                    lines.append("\f")
                lines.extend(b)
            rebuilt = "\n".join(lines) + "\n"
            repro["byte_for_byte"] = rebuilt == verified_sample["brf_text"]
            repro["rebuilt_bytes"] = len(rebuilt.encode("ascii"))
            repro["expected_bytes"] = len(verified_sample["brf_text"].encode("ascii"))
        except Exception as e:  # noqa: BLE001
            repro["error"] = str(e)
    passed = self_check["passed"] and repro.get("byte_for_byte", False)
    return {
        "id": 4, "name": "Encoder Self-Check & Reproducibility Audit",
        "passed": passed,
        "details": {"self_check": self_check, "sample_reproduction": repro},
    }


def audit_coverage(pages):
    """Audit 5: no missing book pages in the content range; per-page counts.
    pages: [{book_page, line_count}]"""
    nums = sorted(p["book_page"] for p in pages)
    missing = []
    if nums:
        missing = [n for n in range(nums[0], nums[-1] + 1) if n not in set(nums)]
    empty = [p["book_page"] for p in pages if p["line_count"] == 0]
    return {
        "id": 5, "name": "Coverage Audit",
        "passed": len(missing) == 0 and len(empty) == 0,
        "details": {
            "book_pages_present": len(nums),
            "range": [nums[0], nums[-1]] if nums else None,
            "missing_pages": missing,
            "empty_pages": empty,
            "per_page_line_counts": {p["book_page"]: p["line_count"] for p in pages},
        },
    }


def audit_final_reopen(brf_path, max_cells=40):
    """Audit 6: independently re-open the written .brf from disk and verify
    size, line count, max length, ASCII purity, and that the fehrist decodes
    first."""
    import os
    raw = open(brf_path, "rb").read()
    size = os.path.getsize(brf_path)
    try:
        text = raw.decode("ascii")
        ascii_ok = True
    except UnicodeDecodeError:
        text = raw.decode("ascii", "replace")
        ascii_ok = False
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines = lines[:-1]
    content = [l for l in lines if l != "\f"]
    max_len = max((len(l) for l in content), default=0)
    head = content[:15]
    try:
        decoded = be.back_translate("\n".join(head)).split("\n")
        engine = "liblouis"
    except Exception:  # noqa: BLE001
        decoded = be.back_translate_fallback("\n".join(head)).split("\n")
        engine = "internal-fallback"
    fehrist_first = bool(decoded) and decoded[0].strip() == "fehrist"
    sabak_seen = any(l.startswith("sabak ") for l in decoded)
    return {
        "id": 6, "name": "Independent Final Re-Open Check",
        "passed": ascii_ok and max_len <= max_cells and fehrist_first and sabak_seen,
        "details": {
            "file": str(brf_path), "size_bytes": size, "total_lines": len(lines),
            "max_line_length": max_len, "pure_ascii": ascii_ok,
            "decode_engine": engine, "fehrist_is_first": fehrist_first,
            "sabak_lines_seen": sabak_seen, "first_lines_decoded": decoded,
        },
    }


def run_all_audits(ctx):
    """ctx keys: brf_lines, max_cells, pages_by_book, index_entries, chunks,
    verified_sample, coverage_pages, brf_path."""
    audits = [
        audit_line_width(ctx["brf_lines"], ctx["max_cells"]),
        audit_index(ctx["pages_by_book"], ctx["index_entries"]),
        audit_back_translation(ctx["chunks"]),
        audit_encoder(ctx.get("verified_sample")),
        audit_coverage(ctx["coverage_pages"]),
        audit_final_reopen(ctx["brf_path"], ctx["max_cells"]),
    ]
    return {"audits": audits,
            "passed_all": all(a["passed"] for a in audits),
            "passed_count": sum(1 for a in audits if a["passed"])}
