"""BrailleForge braille engine.

Encoding model (proven on Asan Sarf Vol 3, 1 Dec 2026):
  print text -> grade-1 cells -> North American Braille ASCII characters,
  i.e. the semantics of liblouis tables en-us-g1.ctb + en-us-brf.dis.

The encoder itself is a deterministic pure-Python mapping that was validated
byte-for-byte against the verified Asan Sarf sample and cross-checked against
the liblouis CLI (`lou_translate`). liblouis forward translation deviates from
this mapping in a few operator-unwanted ways (it inserts a letter sign before a
lone izafat "e" after a hyphen, and reinterprets transliteration apostrophes at
word edges as quotation signs), so the codec is authoritative for encoding and
liblouis is used as the independent back-translation oracle in QA.
"""
import subprocess

TABLES = "en-us-brf.dis,en-us-g1.ctb"

LETTER = {c: c.upper() for c in "abcdefghijklmnopqrstuvwxyz"}
DIGIT2LETTER = {"1": "A", "2": "B", "3": "C", "4": "D", "5": "E",
                "6": "F", "7": "G", "8": "H", "9": "I", "0": "J"}
LETTER2DIGIT = {v: k for k, v in DIGIT2LETTER.items()}
PUNCT = {
    ",": "1",    # dots 2
    ";": "2",    # dots 23
    ":": "3",    # dots 25
    ".": "4",    # dots 256
    "!": "6",    # dots 235
    "(": "7", ")": "7",   # dots 2356 (both parens share one cell in EBAE)
    "?": "8",    # dots 236
    "'": "'",     # dots 3
    "-": "-",     # dots 36
    "/": "/",     # dots 34
    "#": "#",
    " ": " ",
    "<": '"K',    # EBAE less-than: dots 5 + 13 (liblouis round-trip verified)
    ">": ".1",    # EBAE greater-than: dots 46 + 2 (liblouis round-trip verified)
    "&": "@&",    # EBAE ampersand: dots 4 + 12346 (liblouis round-trip verified)
    "\u2741": "99",  # printed verse ornament -> asterisk cells dots 35+35
}
# '"' is stateful: opening (dots 236) -> '8', closing (dots 356) -> '0'


class SingleTokenOverflow(Exception):
    """A single token encodes to more braille cells than the line allows."""

    def __init__(self, token, cells, max_cells):
        self.token = token
        self.cells = cells
        self.max_cells = max_cells
        super().__init__(
            f"single token {token!r} encodes to {cells} cells > max {max_cells}")


def encode_line(s):
    """Encode one logical print line to Braille ASCII. Pure 7-bit ASCII out."""
    out = []
    in_quote = False
    i = 0
    while i < len(s):
        ch = s[i]
        if ch.isdigit():
            j = i
            grp = []
            while j < len(s) and s[j].isdigit():
                grp.append(DIGIT2LETTER[s[j]])
                j += 1
            out.append("#" + "".join(grp))
            i = j
            continue
        if ch == '"':
            out.append("0" if in_quote else "8")
            in_quote = not in_quote
            i += 1
            continue
        if ch in LETTER:
            out.append(LETTER[ch])
        elif ch in PUNCT:
            out.append(PUNCT[ch])
        else:
            raise ValueError(f"unmapped char {ch!r} in line: {s!r}")
        i += 1
    enc = "".join(out)
    assert all(32 <= ord(c) <= 126 for c in enc), f"non-ASCII encoder output: {enc!r}"
    return enc


def encoded_len(s):
    """Exact braille cell count of a print string (digits cost a # sign)."""
    return len(encode_line(s))


def wrap_line_full(text, max_cells=40):
    """Wrap one logical line at word boundaries, measuring ENCODED length.

    The whole line is encoded first (so quote/digit state stays line-local and
    correct), then encoded tokens are grouped; the roman grouping mirrors the
    encoded grouping token-for-token.
    Returns (roman_lines, brf_lines). Raises SingleTokenOverflow naming the
    offending print token if one token alone exceeds max_cells.
    """
    if text == "":
        return [""], [""]
    enc = encode_line(text)
    enc_words = enc.split(" ")
    raw_words = text.split(" ")
    assert len(enc_words) == len(raw_words)
    for rw, ew in zip(raw_words, enc_words):
        if len(ew) > max_cells:
            raise SingleTokenOverflow(rw, len(ew), max_cells)
    roman_lines, brf_lines = [], []
    cur_r, cur_e = None, None
    for rw, ew in zip(raw_words, enc_words):
        if cur_e is None:
            cur_r, cur_e = rw, ew
        elif len(cur_e) + 1 + len(ew) <= max_cells:
            cur_r = cur_r + " " + rw
            cur_e = cur_e + " " + ew
        else:
            roman_lines.append(cur_r)
            brf_lines.append(cur_e)
            cur_r, cur_e = rw, ew
    if cur_e is not None:
        roman_lines.append(cur_r)
        brf_lines.append(cur_e)
    return roman_lines, brf_lines


def wrap_to_braille_cells(text, max_cells=40):
    """Return the wrapped, ENCODED lines for one logical print line."""
    return wrap_line_full(text, max_cells)[1]


# ---------------------------------------------------------------------------
# liblouis CLI oracle (back-translation + cross-checks)
# ---------------------------------------------------------------------------

def _lou(text, backward=False):
    args = ["lou_translate"]
    if backward:
        args.append("-b")
    args.append(TABLES)
    p = subprocess.run(args, input=text.encode("utf-8"),
                       capture_output=True, timeout=120)
    if p.returncode != 0:
        raise RuntimeError(f"lou_translate failed: {p.stderr.decode('utf-8', 'replace')}")
    return p.stdout.decode("utf-8")


def liblouis_available():
    try:
        return _lou("test\n") is not None
    except Exception:
        return False


def back_translate(brf_text):
    """Back-translate Braille ASCII to print text using liblouis (authoritative)."""
    if not brf_text.endswith("\n"):
        brf_text += "\n"
    out = _lou(brf_text, backward=True)
    return out[:-1] if out.endswith("\n") else out


def _decode_line_fallback(s):
    """Internal decoder, used only if the liblouis CLI is unavailable.
    Note: dots-2356 parens decode as '('; callers annotate '()' diffs."""
    out = []
    num_mode = False
    quote_open_next = True
    rev = {v: k for k, v in PUNCT.items() if k not in "()"}
    for ch in s:
        if ch == "#":
            num_mode = True
            continue
        if num_mode and ch in LETTER2DIGIT:
            out.append(LETTER2DIGIT[ch])
            continue
        num_mode = False
        if ch == "8":
            out.append("?" if not quote_open_next else '"')
            if quote_open_next:
                quote_open_next = False
            continue
        if ch == "0":
            out.append('"')
            quote_open_next = True
            continue
        if ch == "7":
            out.append("(")
        elif ch in rev:
            out.append(rev[ch])
        elif ch.isalpha() and ch.isupper():
            out.append(ch.lower())
        else:
            out.append(ch)
    return "".join(out)


def back_translate_fallback(brf_text):
    return "\n".join(_decode_line_fallback(l) for l in brf_text.split("\n"))


# ---------------------------------------------------------------------------
# Token diff with known-convention annotation
# ---------------------------------------------------------------------------

KNOWN_CONVENTIONS = [
    # (source_token, back_translated_token, note)
    ("()", "((", "empty parentheses share one dots-2356 cell in grade-1 braille"),
    ("()", "()", "empty parentheses share one dots-2356 cell in grade-1 braille"),
    ("\u2741", "**", "verse ornament has no braille equivalent; asterisk cells used"),
    ("*", "**", "asterisk-cell ornament round-trips as a double asterisk"),
]


def _classify_pair(src_tok, back_tok):
    for s, b, note in KNOWN_CONVENTIONS:
        if src_tok == s and back_tok == b:
            return note
    # paren-only tokens that differ solely by the shared paren cell
    if src_tok and back_tok and set(src_tok) <= set("()") and set(back_tok) <= set("()"):
        return "parentheses share one dots-2356 cell in grade-1 braille"
    return None


def token_diff(source_text, back_text):
    """Token-by-token diff of source roman text vs back-translated text.

    Returns dict: equal (bool, ignoring known conventions), diffs (real),
    known (annotated KNOWN_BRAILLE_CONVENTION entries), counts.
    """
    import difflib
    src = source_text.split()
    bak = back_text.split()
    diffs, known = [], []
    sm = difflib.SequenceMatcher(a=src, b=bak, autojunk=False)
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            continue
        s_part, b_part = src[i1:i2], bak[j1:j2]
        for k in range(max(len(s_part), len(b_part))):
            s_tok = s_part[k] if k < len(s_part) else None
            b_tok = b_part[k] if k < len(b_part) else None
            note = _classify_pair(s_tok, b_tok) if (s_tok and b_tok) else None
            entry = {"source": s_tok, "back": b_tok, "kind": tag}
            if note:
                entry["annotation"] = "KNOWN_BRAILLE_CONVENTION: " + note
                known.append(entry)
            else:
                diffs.append(entry)
    return {
        "equal": len(diffs) == 0,
        "source_tokens": len(src),
        "back_tokens": len(bak),
        "diffs": diffs,
        "known_conventions": known,
    }


# ---------------------------------------------------------------------------
# Table self-check
# ---------------------------------------------------------------------------

SELF_CHECK_PROBES = [
    ("a", "A"), ("b", "B"), ("c", "C"), ("k", "K"), ("u", "U"), ("z", "Z"),
    ("1", "#A"), ("0", "#J"), ("15", "#AE"), ("1430", "#ADCJ"),
    (".", "4"), (",", "1"), ("?", "8"), ("-", "-"), ("(", "7"), (")", "7"),
    ("asan sarf 2 hissa som", "ASAN SARF #B HISSA SOM"),
]

# Phrase probes where liblouis forward translation agrees with the codec
# (no lone a-j letter words, no edge apostrophes).
LIBLOUIS_PHRASE_PROBES = [
    "asan sarf 2 hissa som",
    "sabak 4 tasreefaat (gardaanein) page 13",
]

# Back-translation-only probes. liblouis FORWARD translation deviates from the
# proven codec on these (it inserts a letter sign ';' before a lone izafat "e"
# after a hyphen: BA-HAQ-;E), which is exactly why the codec is authoritative
# for encoding; liblouis back-translation of the codec output is exact.
LIBLOUIS_BACKWARD_ONLY_PROBES = [
    "jumla huqooq ba-haq-e nashir mahfooz hain",
]


def verify_tables():
    """Run the table self-check: codec probes + liblouis cross-validation."""
    probes = []
    all_ok = True
    for src, expected in SELF_CHECK_PROBES:
        try:
            got = encode_line(src)
            ok = got == expected
        except Exception as e:  # noqa: BLE001
            got, ok = f"ERROR: {e}", False
        all_ok = all_ok and ok
        probes.append({"input": src, "expected": expected, "got": got, "ok": ok})

    lou = {"available": liblouis_available(), "forward_agree": None,
           "backward_agree": None, "details": []}
    if lou["available"]:
        fwd_ok, bwd_ok = True, True
        for phrase in LIBLOUIS_PHRASE_PROBES:
            codec_enc = encode_line(phrase)
            lou_enc = _lou(phrase + "\n").rstrip("\n")
            agree = lou_enc == codec_enc
            fwd_ok = fwd_ok and agree
            back = back_translate(codec_enc)
            bagree = back == phrase
            bwd_ok = bwd_ok and bagree
            lou["details"].append({
                "phrase": phrase, "codec": codec_enc, "liblouis_forward": lou_enc,
                "forward_agree": agree, "back_translated": back,
                "backward_agree": bagree})
        for phrase in LIBLOUIS_BACKWARD_ONLY_PROBES:
            codec_enc = encode_line(phrase)
            back = back_translate(codec_enc)
            bagree = back == phrase
            bwd_ok = bwd_ok and bagree
            lou["details"].append({
                "phrase": phrase, "codec": codec_enc,
                "liblouis_forward": "(known deviation: letter sign inserted "
                                     "before lone letters; codec authoritative)",
                "forward_agree": None, "back_translated": back,
                "backward_agree": bagree})
        lou["forward_agree"] = fwd_ok
        lou["backward_agree"] = bwd_ok
    return {"probes": probes, "all_probes_ok": all_ok, "liblouis": lou,
            "passed": all_ok and (not lou["available"] or
                                  (lou["forward_agree"] and lou["backward_agree"]))}
