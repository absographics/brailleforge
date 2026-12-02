"""BrailleForge Arabic engine — Arabic-script books with Roman Urdu glosses.

MODE "arabic-mixed" (added 2 Dec 2026, per abso's requirement):
  An Arabic book is encoded in ARABIC braille itself, via liblouis table
  ar-ar-g1.utb (Arabic grade 1, Unified Arabic Braille) rendered through the
  SAME display table as the English path (en-us-brf.dis), so one .brf file
  can mix both: Arabic segments use the Arabic table, and wherever the book
  prints an Urdu word or an Urdu meaning/gloss, that portion is written in
  Roman Urdu and encoded with the English grade-1 codec (braille_engine).

SEGMENT MARKUP CONVENTION (the one convention the transcriber uses):
  In a page's source text, a Roman Urdu portion is wrapped in double square
  brackets:  ⟦...⟧   (U+27E6 / U+27E7). Everything outside the markers is
  Arabic. Example source line:
      نَصَرَ يَنْصُرُ ⟦maane: madad karna⟧
  Segments are joined in the .brf with exactly one space cell between them.
  Spaces at segment boundaries collapse to that single separator space.

EMPIRICAL FINDINGS on liblouis 3.29.0 / ar-ar-g1.utb (probed 2 Dec 2026):
  * Fully voweled Arabic round-trips EXACTLY: fatha, damma, kasra, sukoon,
    shadda (incl. shadda+vowel), and all three tanween (064B/064C/064D) each
    get their own cell(s) and back-translate perfectly. Madarsa text can be
    encoded with its harakat intact. See VOWELED_ROUNDTRIP_FAITHFUL = True.
  * Word-by-word encoding equals whole-line encoding on every probed line,
    so cell-exact word wrapping is safe.
  * UNSUPPORTED characters (liblouis emits a literal "\\Xhhhh" escape, which
    is NOT braille): U+0670 superscript (dagger) alef, U+0671 alef wasla,
    U+0653 madda above, U+066C thousands separator, and Urdu-specific
    letters (e.g. U+0679, U+0688, U+0691, U+06CC) — Urdu belongs in ⟦ ⟧.
    U+0624 (waw with hamza, ؤ) encodes to a stray backslash byte whose
    back-translation is empty in liblouis 3.29 — treated as unsupported.
    U+0640 tatweel (kashida) silently mis-encodes as sukoon cells; it is a
    print justification stretch, not a letter, so the pipeline strips it
    and LOGS the strip (never silently).
  * Western digits (0-9) in an Arabic segment encode with the number sign
    but back-translate as Arabic-Indic digits (١٢٣) — the cells are the
    same; only the print reading differs. Arabic-Indic digits round-trip
    exactly.

DEVICE NOTE: a .brf file is raw cells; the Brailliant/Victor Reader shows
the cells as-is. Whether the reader's firmware presents Arabic-table cells
comfortably is NOT verifiable from this machine — the on-device sample
test (arabic-sample/) is the deciding step.
"""
import subprocess

from . import braille_engine as be

AR_TABLES = "en-us-brf.dis,ar-ar-g1.utb"
ROMAN_OPEN = "\u27e6"   # ⟦
ROMAN_CLOSE = "\u27e7"  # ⟧
TATWEEL = "\u0640"

VOWELED_ROUNDTRIP_FAITHFUL = True

# char -> (name, reason) for characters ar-ar-g1.utb (liblouis 3.29) cannot
# encode into real braille cells.
UNSUPPORTED_CHARS = {
    "\u0670": ("superscript (dagger) alef U+0670",
               "Quranic orthography; no cell in ar-ar-g1 — write a full "
               "alef or flag the reading for the operator"),
    "\u0671": ("alef wasla U+0671",
               "no cell in ar-ar-g1 — write a plain alef U+0627"),
    "\u0653": ("madda above U+0653 (combining)",
               "no cell in ar-ar-g1 — use the precomposed letter "
               "U+0622 (آ) instead"),
    "\u066c": ("arabic thousands separator U+066C",
               "no cell in ar-ar-g1 — omit or flag"),
    "\u0624": ("waw with hamza above U+0624 (ؤ)",
               "liblouis 3.29 encodes it to a stray backslash byte whose "
               "back-translation is empty — treated as unsupported"),
    "\u0679": ("urdu letter tte U+0679 (ٹ)", "Urdu script — put the word "
               "in Roman Urdu inside ⟦ ⟧"),
    "\u0688": ("urdu letter ddal U+0688 (ڈ)", "Urdu script — put the word "
               "in Roman Urdu inside ⟦ ⟧"),
    "\u0691": ("urdu letter rre U+0691 (ڑ)", "Urdu script — put the word "
               "in Roman Urdu inside ⟦ ⟧"),
    "\u06be": ("urdu letter heh doachashmi U+06BE (ھ)", "Urdu script — put "
               "the word in Roman Urdu inside ⟦ ⟧"),
    "\u06c1": ("urdu letter heh goal U+06C1 (ہ)", "Urdu script — put the "
               "word in Roman Urdu inside ⟦ ⟧"),
    "\u06cc": ("urdu letter farsi yeh / bari ye U+06CC (ی)", "Urdu script — "
               "put the word in Roman Urdu inside ⟦ ⟧"),
    "\u06d2": ("urdu letter yeh barree U+06D2 (ے)", "Urdu script — put the "
               "word in Roman Urdu inside ⟦ ⟧"),
}

# Self-check probes: (source, expected BRF) — verified against lou_translate
# on this machine, 2 Dec 2026.
SELF_CHECK_PROBES = [
    ("نَصَرَ", "N1&1R1"),
    ("بَابُ التَّصْرِيفِ", "B1ABU ALT1,&3REIFE"),
    ("اِقْرَأْ بِاسْمِ رَبِّكَ", "AEQ3R1/3 BEAS3ME R1BE,K1"),
]

# Stored verified Arabic sample for the reproducibility audit.
VERIFIED_ARABIC_SAMPLE = {
    "source": "نَصَرَ يَنْصُرُ نَصْرًا فَهُوَ نَاصِرٌ وَمَنْصُورٌ",
    "brf": "N1&1R1 I1N3&URU N1&3R2A F1HUW1 N1A&ER5 W1M1N3&UWR5",
}


class UnsupportedArabicError(ValueError):
    """Arabic text contains characters ar-ar-g1 cannot encode as braille.

    .problems: list of dicts {char, codepoint, name, reason}. Raised instead
    of ever emitting liblouis's \\X escape garbage into a .brf file."""

    def __init__(self, problems):
        self.problems = problems
        summary = "; ".join(
            f"{p['codepoint']} ({p['name']})" for p in problems)
        super().__init__(f"unsupported arabic character(s): {summary}")


# ---------------------------------------------------------------------------
# liblouis CLI plumbing (batched, line-in/line-out)
# ---------------------------------------------------------------------------

def _lou_batch(lines, tables, backward=False):
    if not lines:
        return []
    args = ["lou_translate"]
    if backward:
        args.append("-b")
    args.append(tables)
    inp = ("\n".join(lines) + "\n").encode("utf-8")
    p = subprocess.run(args, input=inp, capture_output=True, timeout=300)
    if p.returncode != 0:
        raise RuntimeError(
            f"lou_translate failed: {p.stderr.decode('utf-8', 'replace')}")
    out = p.stdout.decode("utf-8")
    if out.endswith("\n"):
        out = out[:-1]
    return out.split("\n")


def arabic_tables_available():
    try:
        return _lou_batch(["نصر"], AR_TABLES) == ["N&R"]
    except Exception:  # noqa: BLE001
        return False


# ---------------------------------------------------------------------------
# Support analysis / warnings
# ---------------------------------------------------------------------------

def find_unsupported(text):
    """Return problem dicts for every unsupported character present."""
    problems = []
    seen = set()
    for ch in text:
        if ch in UNSUPPORTED_CHARS and ch not in seen:
            seen.add(ch)
            name, reason = UNSUPPORTED_CHARS[ch]
            problems.append({"char": ch, "codepoint": f"U+{ord(ch):04X}",
                             "name": name, "reason": reason})
    return problems


def warnings_for(text):
    """Structured warnings about an Arabic segment — never hidden.

    kinds: unsupported_character, tatweel, latin_letters_in_arabic,
    western_digits_in_arabic."""
    warns = []
    for p in find_unsupported(text):
        warns.append({"kind": "unsupported_character", **p})
    n_tat = text.count(TATWEEL)
    if n_tat:
        warns.append({"kind": "tatweel", "count": n_tat,
                      "detail": "tatweel (kashida) mis-encodes as sukoon "
                                "cells; strip it (logged) before encoding"})
    latin = sorted({c for c in text if c.isascii() and c.isalpha()})
    if latin:
        warns.append({"kind": "latin_letters_in_arabic", "chars": latin,
                      "detail": "latin letters inside an arabic segment "
                                "encode as arabic-letter cells — the word "
                                "probably belongs in ⟦ ⟧ as roman urdu"})
    if any(c.isascii() and c.isdigit() for c in text):
        warns.append({"kind": "western_digits_in_arabic",
                      "detail": "western digits encode with the number "
                                "sign but back-translate as arabic-indic "
                                "digits (١٢٣); cells are unaffected"})
    return warns


# ---------------------------------------------------------------------------
# Encoding
# ---------------------------------------------------------------------------

def _validate_brf(enc, source):
    if "\\" in enc or not all(32 <= ord(c) <= 126 for c in enc):
        raise RuntimeError(
            f"liblouis produced invalid BRF for {source!r}: {enc!r} "
            "(escape sequence or non-BRf byte — character unsupported?)")


def encode_arabic(text, strip_tatweel=False):
    """Encode one Arabic string (no newlines) to BRF via ar-ar-g1.utb +
    en-us-brf.dis. Pure 7-bit ASCII out. Raises UnsupportedArabicError for
    characters the table cannot encode (incl. tatweel unless stripped)."""
    if text == "":
        return ""
    if TATWEEL in text:
        if strip_tatweel:
            text = text.replace(TATWEEL, "")
        else:
            raise UnsupportedArabicError([{
                "char": TATWEEL, "codepoint": "U+0640",
                "name": "tatweel / kashida U+0640",
                "reason": "print justification stretch, not a letter; "
                          "mis-encodes as sukoon cells — strip it (the "
                          "pipeline strips and logs it) or remove it"}])
    problems = find_unsupported(text)
    if problems:
        raise UnsupportedArabicError(problems)
    enc = _lou_batch([text], AR_TABLES)[0]
    _validate_brf(enc, text)
    return enc


def encode_arabic_lines(lines, strip_tatweel=False):
    """Batch version of encode_arabic for a list of lines."""
    cleaned = []
    for text in lines:
        if TATWEEL in text and strip_tatweel:
            text = text.replace(TATWEEL, "")
        problems = find_unsupported(text)
        if problems or (TATWEEL in text and not strip_tatweel):
            # fall back to the single-line path for a precise error
            encode_arabic(text, strip_tatweel=strip_tatweel)
        cleaned.append(text)
    if not cleaned:
        return []
    encs = _lou_batch(cleaned, AR_TABLES)
    for src, enc in zip(cleaned, encs):
        _validate_brf(enc, src)
    return encs


def back_translate_arabic(brf_text):
    """Back-translate BRF (Arabic-table lines) to Arabic print text."""
    lines = brf_text.split("\n")
    return "\n".join(_lou_batch(lines, AR_TABLES, backward=True))


def encode_roman(text):
    return be.encode_line(text)


def back_translate_roman(brf_text):
    try:
        return be.back_translate(brf_text)
    except Exception:  # noqa: BLE001
        return be.back_translate_fallback(brf_text)


# ---------------------------------------------------------------------------
# Mixed lines: parsing, encoding, wrapping
# ---------------------------------------------------------------------------

def parse_mixed_line(line):
    """Split a source line into [(text, lang)] with lang in {"ar", "roman"}.
    Text outside ⟦ ⟧ is Arabic; inside is Roman Urdu. Raises ValueError on
    unbalanced markers."""
    segments = []
    buf = ""
    lang = "ar"
    i = 0
    while i < len(line):
        ch = line[i]
        if ch == ROMAN_OPEN:
            if lang == "roman":
                raise ValueError(f"nested ⟦ in line: {line!r}")
            if buf.strip():
                segments.append((buf.strip(), lang))
            buf, lang = "", "roman"
        elif ch == ROMAN_CLOSE:
            if lang != "roman":
                raise ValueError(f"unmatched ⟧ in line: {line!r}")
            if buf.strip():
                segments.append((buf.strip(), lang))
            buf, lang = "", "ar"
        else:
            buf += ch
        i += 1
    if lang == "roman":
        raise ValueError(f"unclosed ⟦ in line: {line!r}")
    if buf.strip():
        segments.append((buf.strip(), lang))
    return segments


def format_mixed_line(segments):
    """Rebuild a marked source line from segments (markers around roman)."""
    parts = []
    for text, lang in segments:
        parts.append(f"{ROMAN_OPEN}{text}{ROMAN_CLOSE}" if lang == "roman"
                     else text)
    return " ".join(parts)


def parse_urdu_mixed_line(line):
    """Inverse convention for mode "urdu-mixed" (Urdu book, Part-2 style):
    text OUTSIDE ⟦ ⟧ is Roman Urdu; text INSIDE ⟦ ⟧ is Arabic script.
    Returns [(text, lang)] with lang in {"roman", "ar"}. Raises ValueError
    on unbalanced markers."""
    segments = []
    buf = ""
    lang = "roman"
    for ch in line:
        if ch == ROMAN_OPEN:
            if lang == "ar":
                raise ValueError(f"nested ⟦ in line: {line!r}")
            if buf.strip():
                segments.append((buf.strip(), lang))
            buf, lang = "", "ar"
        elif ch == ROMAN_CLOSE:
            if lang != "ar":
                raise ValueError(f"unmatched ⟧ in line: {line!r}")
            if buf.strip():
                segments.append((buf.strip(), lang))
            buf, lang = "", "roman"
        else:
            buf += ch
    if lang == "ar":
        raise ValueError(f"unclosed ⟦ in line: {line!r}")
    if buf.strip():
        segments.append((buf.strip(), lang))
    return segments


def format_urdu_mixed_line(segments):
    """Rebuild an urdu-mixed source line (markers around ARABIC segments)."""
    parts = []
    for text, lang in segments:
        parts.append(f"{ROMAN_OPEN}{text}{ROMAN_CLOSE}" if lang == "ar"
                     else text)
    return " ".join(parts)


def encode_segments(segments, strip_tatweel=False):
    """Encode a segment list to one BRF line: each segment with its own
    table, joined by exactly one space cell. Asserts the cell accounting:
    len(joined) == sum(len(segment encodings)) + (n_segments - 1)."""
    encs = []
    for text, lang in segments:
        text = text.strip()
        if not text:
            continue
        encs.append(encode_arabic(text, strip_tatweel=strip_tatweel)
                    if lang == "ar" else encode_roman(text))
    joined = " ".join(encs)
    expected = sum(len(e) for e in encs) + max(0, len(encs) - 1)
    assert len(joined) == expected, (joined, expected)
    return joined


def segments_cell_len(segments, strip_tatweel=False):
    return len(encode_segments(segments, strip_tatweel=strip_tatweel))


def _segment_word_pairs(segments, strip_tatweel=False):
    """Flatten segments to [(source_word, brf_word)] in reading order.
    Arabic words are batch-encoded per segment; a Roman segment is encoded
    whole (the English codec is stateful for quotes/digits) then split."""
    pairs = []
    for text, lang in segments:
        text = text.strip()
        if not text:
            continue
        words = text.split(" ")
        if lang == "ar":
            enc_words = encode_arabic_lines(words,
                                            strip_tatweel=strip_tatweel)
        else:
            enc_words = encode_roman(text).split(" ")
            assert len(enc_words) == len(words)
        pairs.extend(zip(words, enc_words))
    return pairs


def wrap_mixed_segments(segments, max_cells=40, strip_tatweel=False):
    """Cell-exact word wrapping for a mixed line, measuring ENCODED cells.

    Returns (marked_source_lines, brf_lines): the wrapped source with the
    ⟦ ⟧ convention re-applied per line, and the wrapped BRF lines.
    Raises be.SingleTokenOverflow naming the offending word."""
    if not segments:
        return [""], [""]
    pairs = _segment_word_pairs(segments, strip_tatweel=strip_tatweel)
    if not pairs:
        return [""], [""]
    # word -> its segment lang, for re-marking wrapped source lines
    langs = []
    for text, lang in segments:
        text = text.strip()
        if text:
            langs.extend([lang] * len(text.split(" ")))
    for (rw, ew), _lang in zip(pairs, langs):
        if len(ew) > max_cells:
            raise be.SingleTokenOverflow(rw, len(ew), max_cells)
    src_lines, brf_lines = [], []
    cur_s, cur_e = [], []
    cur_len = 0
    for (rw, ew), lang in zip(pairs, langs):
        add = len(ew) if not cur_e else len(ew) + 1
        if cur_e and cur_len + add > max_cells:
            src_lines.append((cur_s, cur_e))
            cur_s, cur_e, cur_len = [], [], 0
            add = len(ew)
        cur_s.append((rw, lang))
        cur_e.append(ew)
        cur_len += add
    if cur_e:
        src_lines.append((cur_s, cur_e))
    marked = []
    for words, _ews in src_lines:
        segs = []
        for w, lang in words:
            if segs and segs[-1][1] == lang:
                segs[-1] = (segs[-1][0] + " " + w, lang)
            else:
                segs.append((w, lang))
        marked.append(format_mixed_line(segs))
    return marked, [" ".join(ews) for _ws, ews in src_lines]


def wrap_mixed_line(line, max_cells=40, strip_tatweel=False):
    """Parse a marked source line and wrap it. Returns (marked, brf)."""
    return wrap_mixed_segments(parse_mixed_line(line), max_cells,
                               strip_tatweel=strip_tatweel)


def wrap_arabic_line(text, max_cells=40, strip_tatweel=False):
    """Wrap a purely Arabic line. Returns (source_lines, brf_lines)."""
    return wrap_mixed_segments([(text, "ar")], max_cells,
                               strip_tatweel=strip_tatweel)


def back_translate_segments(segments, brf_line):
    """Back-translate one BRF line segment-wise (the BRF words of each
    segment decoded with that segment's table) for QA comparison."""
    words = brf_line.split(" ") if brf_line else []
    out = []
    wi = 0
    for text, lang in segments:
        text = text.strip()
        if not text:
            continue
        n = len(text.split(" "))
        seg_words = words[wi:wi + n]
        wi += n
        seg_brf = " ".join(seg_words)
        out.append(back_translate_arabic(seg_brf) if lang == "ar"
                   else back_translate_roman(seg_brf))
    return " ".join(out)


# ---------------------------------------------------------------------------
# Self-check
# ---------------------------------------------------------------------------

def verify_arabic_tables():
    """Arabic table self-check: codec probes + verified-sample reproduction
    + voweled round-trip probes. Mirrors braille_engine.verify_tables()."""
    probes = []
    all_ok = True
    available = arabic_tables_available()
    if available:
        for src, expected in SELF_CHECK_PROBES:
            try:
                got = encode_arabic(src)
                ok = got == expected
            except Exception as e:  # noqa: BLE001
                got, ok = f"ERROR: {e}", False
            all_ok = all_ok and ok
            probes.append({"input": src, "expected": expected,
                           "got": got, "ok": ok})
        repro_ok = (encode_arabic(VERIFIED_ARABIC_SAMPLE["source"])
                    == VERIFIED_ARABIC_SAMPLE["brf"])
        rt_ok = all(
            back_translate_arabic(encode_arabic(s)) == s
            for s, _e in SELF_CHECK_PROBES)
    else:
        repro_ok = rt_ok = False
    return {"available": available, "probes": probes,
            "all_probes_ok": all_ok and available,
            "sample_reproduction_ok": repro_ok,
            "voweled_roundtrip_ok": rt_ok,
            "voweled_roundtrip_faithful": VOWELED_ROUNDTRIP_FAITHFUL,
            "passed": available and all_ok and repro_ok and rt_ok}
