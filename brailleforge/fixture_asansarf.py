"""Loader that turns the manually produced Asan Sarf Vol 3 roman text
(~/workspace/braille/Asan-Sarf-Vol3-roman.txt) into a BrailleForge project
state, so the app pipeline can be proven end-to-end on real data.

Manual file layout: blocks separated by '=== page break ===' lines.
Block 0 = fehrist (rebuilt from the index, not reused), block 1 = title page
(PDF p.2), blocks 2..105 = PDF pp.3..106; PDF p.106 is the back cover, the
rest are book pages with book_page = pdf_page - 1.
"""

KNOWN_INDEX = [
    ("asatiza se guzarish", 2), ("abwaab ka bayaan", 7),
    ("haft aqsaam ka bayaan", 11), ("tasreefaat (gardaanein)", 13),
    ("mahmooz ka bayaan", 13), ("mu'tal ka bayaan", 17),
    ("misaal-e waawi ka bayaan", 18), ("misaal-e yaai ka bayaan", 33),
    ("ajwaf ka bayaan", 35), ("ajwaf-e waawi ka bayaan", 37),
    ("ajwaf-e yaai ka bayaan", 55), ("naaqis ka bayaan", 64),
    ("naaqis waawi ka bayaan", 65), ("naaqis-e yaai ka bayaan", 79),
    ("lafeef ka bayaan", 90), ("muzaa'af ka bayaan", 92),
    ("murakkabaat ka bayaan", 98), ("khaasiyat ka bayaan", 103),
]

# A few of the 123 readings flagged during the manual conversion (the full log
# lives in the manual work report); included so the bundle CSV is realistic.
KNOWN_FLAGS = [
    {"book_page": 4, "line": "", "word": "laa yaf'al / laa yaf'ala / laa yaf'alanna",
     "chosen": "as written", "reason": "harakat of the three fi'l-e nahi forms too small to read with certainty", "status": "OPEN"},
    {"book_page": 6, "line": "", "word": "maa baha",
     "chosen": "maa baha", "reason": "printed as 'maabaha'; could be maa baha or maa bihi", "status": "OPEN"},
    {"book_page": 20, "line": "", "word": "laya'idanna",
     "chosen": "laya'idanna", "reason": "two-column laam-e taakeed gardaan; form split across the column break in print", "status": "OPEN"},
    {"book_page": 52, "line": "", "word": "()",
     "chosen": "()", "reason": "empty parenthesis pair printed between ma'roof and majhool halves of gardaan lines; meaning unclear", "status": "OPEN"},
    {"book_page": 71, "line": "", "word": "ud'in",
     "chosen": "ud'in (kept twice)", "reason": "appears at one line's end with marker (8) and again at the next line's start; possible print duplication", "status": "OPEN"},
    {"book_page": 104, "line": "", "word": "14",
     "chosen": "14", "reason": "printed Urdu digit ambiguous between 13 and 14; sequence supports 14", "status": "OPEN"},
]


def load_state(roman_path):
    text = open(roman_path, encoding="utf-8").read()
    if text.endswith("\n"):
        text = text[:-1]
    blocks, cur = [], []
    for line in text.split("\n"):
        if line == "=== page break ===":
            blocks.append(cur)
            cur = []
        else:
            cur.append(line)
    blocks.append(cur)
    assert len(blocks) == 106, f"expected 106 blocks, got {len(blocks)}"

    pages = {}
    # block 1 -> PDF 2 (title page); blocks 2..105 -> PDF 3..106
    pages["2"] = {"role": "TITLE_PAGE", "text": "\n".join(blocks[1]),
                  "headings": []}
    for bi in range(2, len(blocks)):
        pdf = bi + 1
        role = "BACK_COVER" if pdf == 106 else "BOOK_CONTENT"
        pages[str(pdf)] = {"role": role, "text": "\n".join(blocks[bi]),
                           "headings": []}
    # mark the known index headings on their book pages (pdf = book + 1)
    for title, book in KNOWN_INDEX:
        pg = pages[str(book + 1)]
        lines = pg["text"].split("\n")
        for i, ln in enumerate(lines):
            if ln == title or ln.startswith(title + " "):
                pg["headings"].append(i)
                break
        else:
            raise AssertionError(f"heading {title!r} not found on book page {book}")
    return {
        "slug": "asan-sarf-vol3",
        "title": "Asan Sarf, Volume 3",
        "author": "Hazrat Maulana Saeed Ahmad Sahab Palanpuri",
        "publisher": "Maktaba Hijaz, Deoband",
        "max_cells": 40,
        "offset": 1,
        "pdf_pages": 106,
        "pages": pages,
        "index": [{"sabak": i + 1, "heading": t, "book_page": b}
                  for i, (t, b) in enumerate(KNOWN_INDEX)],
        "flags": list(KNOWN_FLAGS),
        "normalizer": {},
    }
