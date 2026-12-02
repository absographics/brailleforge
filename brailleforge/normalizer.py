"""Deterministic, LOGGED normalization for Roman Urdu transcription lines.

Rules never alter wording or content; they only fix representation issues that
would otherwise encode wrongly (spec section 5). Every change is recorded in a
diff log with counts and examples so an operator can audit exactly what moved.
"""
import unicodedata

DEFAULT_CONFIG = {
    "enforce_lowercase": True,     # book text is all-lowercase by house rule
    "paradigm_zero_fix": True,     # isolated '0' between word tokens -> 'o'
    "ornament_to_asterisk": False, # spec 5.4 "as configured": default keeps the
                                   # ornament char in the roman text; the codec
                                   # emits the asterisk cells (proven convention)
    "strip_diacritics": True,      # NFKD-strip accents; smart quotes/dashes -> ASCII
}

ARROWS = {"\u2192": "->", "\u21d2": "->", "\u2190": "<-", "\u21d0": "<-"}
ORNAMENT = "\u2741"  # ❁
_SYMBOL_FIXES = {
    "\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"',
    "\u2013": "-", "\u2014": "-", "\u00a0": " ",
}


class DiffLog:
    def __init__(self):
        self.counts = {}
        self.examples = {}

    def add(self, rule, n=1, example=None):
        self.counts[rule] = self.counts.get(rule, 0) + n
        if example is not None:
            ex = self.examples.setdefault(rule, [])
            if len(ex) < 8:
                ex.append(example)

    def to_dict(self):
        return {"counts": dict(self.counts),
                "examples": {k: list(v) for k, v in self.examples.items()}}


def _strip_diacritics(line, log):
    out = []
    for ch in line:
        if ch in _SYMBOL_FIXES:
            log.add("symbol_to_ascii", 1, f"{ch!r} -> {_SYMBOL_FIXES[ch]!r}")
            out.append(_SYMBOL_FIXES[ch])
            continue
        decomp = unicodedata.normalize("NFKD", ch)
        if len(decomp) > 1 or (decomp and ord(decomp[0]) < 128 and decomp != ch):
            base = "".join(c for c in decomp if not unicodedata.combining(c))
            if base and all(ord(c) < 128 for c in base):
                log.add("diacritic_stripped", 1, f"{ch!r} -> {base!r}")
                out.append(base)
                continue
        if unicodedata.combining(ch):
            log.add("diacritic_stripped", 1, f"combining mark {ch!r} dropped")
            continue
        out.append(ch)
    return "".join(out)


def _fix_arrows(line, log):
    for uni, asc in ARROWS.items():
        n = line.count(uni)
        if n:
            log.add("unicode_arrow", n, f"{uni} -> {asc}")
            line = line.replace(uni, asc)
    return line


def _fix_paradigm_zero(line, log):
    """Isolated '0' (or '(0)') sitting between word tokens is the printed
    paradigm separator misread as a digit; as a digit it would encode as #J.
    Convert to 'o' and log every single occurrence for operator review."""
    toks = line.split(" ")
    changed = False

    def _neighbour_has_letter(idx, step):
        j = idx + step
        while 0 <= j < len(toks):
            if any(c.isalnum() for c in toks[j]):
                return any(c.isalpha() for c in toks[j])
            j += step
        return False

    for i, tok in enumerate(toks):
        bare = tok.strip("()")
        if bare != "0" or tok not in ("0", "(0)"):
            continue
        if _neighbour_has_letter(i, -1) and _neighbour_has_letter(i, +1):
            toks[i] = "o" if tok == "0" else "(o)"
            changed = True
            log.add("zero_separator_to_o", 1,
                    f"line {line!r}: token {i} {tok!r} -> {toks[i]!r}")
    return " ".join(toks) if changed else line


def normalize_line(line, config=None, log=None):
    cfg = dict(DEFAULT_CONFIG)
    if config:
        cfg.update(config)
    if log is None:
        log = DiffLog()
    if cfg["strip_diacritics"]:
        line = _strip_diacritics(line, log)
    line = _fix_arrows(line, log)
    if ORNAMENT in line:
        if cfg["ornament_to_asterisk"]:
            log.add("ornament_to_asterisk", line.count(ORNAMENT),
                    "ornament -> *")
            line = line.replace(ORNAMENT, "*")
        else:
            log.add("ornament_preserved_for_codec", line.count(ORNAMENT),
                    "ornament kept in roman text; codec emits asterisk cells")
    if cfg["paradigm_zero_fix"]:
        line = _fix_paradigm_zero(line, log)
    if cfg["enforce_lowercase"] and line != line.lower():
        n = sum(1 for c in line if c.isupper())
        log.add("lowercased_chars", n, f"{line!r} -> {line.lower()!r}")
        line = line.lower()
    return line


def normalize_lines(lines, config=None):
    """Normalize a list of lines; returns (new_lines, diff_log_dict)."""
    log = DiffLog()
    out = [normalize_line(l, config, log) for l in lines]
    return out, log.to_dict()
