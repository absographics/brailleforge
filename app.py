#!/usr/bin/env python3
"""BrailleForge web app - Python stdlib only (http.server), JSON file state.

Run:  python3 app.py --port 8765     (or ./run.sh)
Hosted: if the PORT env var is set, the app listens on it and binds
0.0.0.0; the BRAILLEFORGE_DATA env var overrides the data directory.
State: <data>/<slug>/project.json ; uploads: <data>/<slug>/source.pdf ;
thumbnails: <data>/<slug>/thumbs/ ; exports: <data>/<slug>/export/
Health check: GET /health -> 200 "ok".
"""
import argparse
import json
import os
import re
import subprocess
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, unquote

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from brailleforge import pipeline as pl          # noqa: E402
from brailleforge import qa_auditor as qa        # noqa: E402

ROOT = os.path.dirname(os.path.abspath(__file__))
# Data directory: BRAILLEFORGE_DATA env var when set (hosted deployment),
# otherwise the data/ folder next to this file (local behaviour, unchanged).
DATA = os.path.abspath(os.environ.get("BRAILLEFORGE_DATA")
                       or os.path.join(ROOT, "data"))
ROLES = ["FRONT_COVER", "TITLE_PAGE", "BOOK_CONTENT", "BACK_COVER", "SKIP"]


def slugify(title):
    s = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")
    return s or "book"


def pdir(slug):
    return os.path.join(DATA, slug)


def state_path(slug):
    return os.path.join(pdir(slug), "project.json")


def load_state(slug):
    with open(state_path(slug), encoding="utf-8") as f:
        return json.load(f)


def save_state(slug, state):
    os.makedirs(pdir(slug), exist_ok=True)
    tmp = state_path(slug) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=1)
    os.replace(tmp, state_path(slug))


def list_projects():
    out = []
    if os.path.isdir(DATA):
        for slug in sorted(os.listdir(DATA)):
            try:
                st = load_state(slug)
            except Exception:  # noqa: BLE001
                continue
            pages = st.get("pages", {})
            done = sum(1 for p in pages.values() if (p.get("text") or "").strip())
            out.append({"slug": slug, "title": st.get("title", slug),
                        "author": st.get("author", ""),
                        "max_cells": st.get("max_cells", 40),
                        "pdf_pages": st.get("pdf_pages"),
                        "pages_with_text": done,
                        "total_pages": len(pages)})
    return out


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    # -- plumbing -------------------------------------------------------------
    def log_message(self, fmt, *args):
        sys.stderr.write("%s - %s\n" % (self.address_string(), fmt % args))

    def _send(self, code, body, ctype="application/json"):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        elif isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self):
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b"{}"
        return json.loads(raw.decode("utf-8") or "{}")

    def _err(self, code, msg):
        self._send(code, {"error": msg})

    # -- routing ----------------------------------------------------------------
    def do_GET(self):
        path = unquote(urlparse(self.path).path)
        if path == "/health":
            return self._send(200, "ok", "text/plain; charset=utf-8")
        if path == "/":
            return self._send(200, UI_HTML, "text/html; charset=utf-8")
        m = re.match(r"^/api/projects$", path)
        if m:
            return self._send(200, list_projects())
        m = re.match(r"^/api/projects/([\w-]+)$", path)
        if m:
            slug = m.group(1)
            if not os.path.exists(state_path(slug)):
                return self._err(404, "project not found")
            st = load_state(slug)
            pages = {}
            for pdf, pg in st.get("pages", {}).items():
                pages[pdf] = {"role": pg.get("role", "BOOK_CONTENT"),
                              "book_page": (int(pdf) - st.get("offset", 1)
                                            if pg.get("role") == "BOOK_CONTENT" else None),
                              "lines": len((pg.get("text") or "").split("\n"))
                              if pg.get("text") else 0,
                              "headings": pg.get("headings", [])}
            return self._send(200, {"slug": slug, "title": st.get("title"),
                                    "author": st.get("author"),
                                    "publisher": st.get("publisher"),
                                    "max_cells": st.get("max_cells", 40),
                                    "offset": st.get("offset", 1),
                                    "pdf_pages": st.get("pdf_pages"),
                                    "pages": pages, "flags": st.get("flags", []),
                                    "has_saved_index": bool(st.get("index"))})
        m = re.match(r"^/api/projects/([\w-]+)/page/(\d+)$", path)
        if m:
            slug, pdf = m.group(1), m.group(2)
            st = load_state(slug)
            pg = st.get("pages", {}).get(pdf)
            if pg is None:
                return self._err(404, "page not found")
            return self._send(200, {"pdf_page": int(pdf), "role": pg.get("role"),
                                    "book_page": (int(pdf) - st.get("offset", 1)
                                                  if pg.get("role") == "BOOK_CONTENT" else None),
                                    "text": pg.get("text", ""),
                                    "headings": pg.get("headings", [])})
        m = re.match(r"^/api/projects/([\w-]+)/index$", path)
        if m:
            slug = m.group(1)
            st = load_state(slug)
            proj = pl.project_from_state(st)
            return self._send(200, {"entries": proj["index"],
                                    "source": "saved" if st.get("index") else "auto"})
        m = re.match(r"^/api/projects/([\w-]+)/thumb/(\d+)$", path)
        if m:
            slug, pdf = m.group(1), int(m.group(2))
            tdir = os.path.join(pdir(slug), "thumbs")
            if os.path.isdir(tdir):
                for fn in os.listdir(tdir):
                    mm = re.search(r"-(\d+)\.jpg$", fn)
                    if mm and int(mm.group(1)) == pdf:
                        with open(os.path.join(tdir, fn), "rb") as f:
                            return self._send(200, f.read(), "image/jpeg")
            return self._err(404, "thumbnail not found")
        m = re.match(r"^/api/projects/([\w-]+)/export/([\w.\-]+)$", path)
        if m:
            slug, name = m.group(1), m.group(2)
            fp = os.path.join(pdir(slug), "export", name)
            if os.path.isfile(fp) and os.path.basename(fp) == name:
                ctype = ("text/html; charset=utf-8" if name.endswith(".html")
                         else "text/plain; charset=utf-8")
                with open(fp, "rb") as f:
                    data = f.read()
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Disposition",
                                 f'attachment; filename="{name}"')
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)
                return
            return self._err(404, "export file not found")
        return self._err(404, "not found")

    def do_POST(self):
        path = unquote(urlparse(self.path).path)
        if path == "/api/projects":
            body = self._read_json()
            title = (body.get("title") or "").strip()
            if not title:
                return self._err(400, "title is required")
            slug = slugify(title)
            base, n = slug, 2
            while os.path.exists(state_path(slug)):
                slug = f"{base}-{n}"
                n += 1
            st = {"slug": slug, "title": title,
                  "author": body.get("author", ""),
                  "publisher": body.get("publisher", ""),
                  "mode": body.get("mode") if body.get("mode") in
                          ("urdu-roman", "arabic-mixed") else "urdu-roman",
                  "max_cells": int(body.get("max_cells", 40)),
                  "offset": 1, "pdf_pages": None, "pages": {},
                  "index": None, "flags": [], "normalizer": {}}
            save_state(slug, st)
            return self._send(201, {"slug": slug})
        m = re.match(r"^/api/projects/([\w-]+)/pdf$", path)
        if m:
            return self._handle_pdf_upload(m.group(1))
        m = re.match(r"^/api/projects/([\w-]+)/mapping$", path)
        if m:
            slug = m.group(1)
            body = self._read_json()
            st = load_state(slug)
            if "offset" in body:
                st["offset"] = int(body["offset"])
            for pdf, role in (body.get("roles") or {}).items():
                if role in ROLES and pdf in st.get("pages", {}):
                    st["pages"][pdf]["role"] = role
            save_state(slug, st)
            return self._send(200, {"ok": True})
        m = re.match(r"^/api/projects/([\w-]+)/index/verify$", path)
        if m:
            slug = m.group(1)
            st = load_state(slug)
            proj = pl.project_from_state(st)
            pages_by_book = {p["book_page"]: p["lines"] for p in proj["pages"]}
            r = qa.audit_index(pages_by_book, proj["index"])
            return self._send(200, r)
        m = re.match(r"^/api/projects/([\w-]+)/flags$", path)
        if m:
            slug = m.group(1)
            body = self._read_json()
            st = load_state(slug)
            st.setdefault("flags", []).append({
                "book_page": body.get("book_page", ""), "line": "",
                "word": body.get("word", ""), "chosen": body.get("chosen", ""),
                "reason": body.get("reason", ""), "status": "OPEN"})
            save_state(slug, st)
            return self._send(201, {"ok": True, "flags": st["flags"]})
        m = re.match(r"^/api/projects/([\w-]+)/assemble$", path)
        if m:
            slug = m.group(1)
            st = load_state(slug)
            proj = pl.project_from_state(st)
            out_dir = os.path.join(pdir(slug), "export")
            res = pl.run_pipeline(proj, out_dir)
            res["files"] = {k: os.path.basename(v) for k, v in res["files"].items()}
            return self._send(200, res)
        return self._err(404, "not found")

    def do_PUT(self):
        path = unquote(urlparse(self.path).path)
        m = re.match(r"^/api/projects/([\w-]+)/page/(\d+)$", path)
        if m:
            slug, pdf = m.group(1), m.group(2)
            body = self._read_json()
            st = load_state(slug)
            pg = st.setdefault("pages", {}).setdefault(
                pdf, {"role": "BOOK_CONTENT", "text": "", "headings": []})
            text = body.get("text", "")
            if text.endswith("\n"):
                text = text[:-1]  # exactly one artifact trailing newline
            pg["text"] = text
            pg["headings"] = sorted(int(i) for i in body.get("headings", []))
            save_state(slug, st)
            return self._send(200, {"ok": True})
        m = re.match(r"^/api/projects/([\w-]+)/index$", path)
        if m:
            slug = m.group(1)
            body = self._read_json()
            st = load_state(slug)
            entries = []
            for i, e in enumerate(body.get("entries", [])):
                entries.append({"sabak": i + 1,
                                "heading": (e.get("heading") or "").strip(),
                                "book_page": int(e.get("book_page") or 0)})
            st["index"] = entries
            save_state(slug, st)
            return self._send(200, {"ok": True, "entries": entries})
        return self._err(404, "not found")

    # -- PDF upload -------------------------------------------------------------
    def _handle_pdf_upload(self, slug):
        if not os.path.exists(state_path(slug)):
            return self._err(404, "project not found")
        ctype = self.headers.get("Content-Type", "")
        mm = re.search(r"boundary=(.+)", ctype)
        if not mm:
            return self._err(400, "expected multipart/form-data")
        boundary = mm.group(1).strip().encode()
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n)
        pdf_bytes = None
        for part in raw.split(b"--" + boundary):
            if b'name="pdf"' in part:
                head, _, content = part.partition(b"\r\n\r\n")
                if content.endswith(b"\r\n"):
                    content = content[:-2]
                pdf_bytes = content
                break
        if not pdf_bytes:
            return self._err(400, "no pdf file part found")
        os.makedirs(pdir(slug), exist_ok=True)
        pdf_path = os.path.join(pdir(slug), "source.pdf")
        with open(pdf_path, "wb") as f:
            f.write(pdf_bytes)
        info = subprocess.run(["pdfinfo", pdf_path], capture_output=True,
                              text=True).stdout
        pm = re.search(r"^Pages:\s+(\d+)", info, re.M)
        pages_n = int(pm.group(1)) if pm else 0
        tdir = os.path.join(pdir(slug), "thumbs")
        os.makedirs(tdir, exist_ok=True)
        subprocess.run(["pdftoppm", "-jpeg", "-r", "40", pdf_path,
                        os.path.join(tdir, "page")], capture_output=True)
        st = load_state(slug)
        st["pdf_pages"] = pages_n
        for i in range(1, pages_n + 1):
            key = str(i)
            if key not in st["pages"]:
                role = ("FRONT_COVER" if i == 1 else
                        "TITLE_PAGE" if i == 2 else "BOOK_CONTENT")
                st["pages"][key] = {"role": role, "text": "", "headings": []}
        save_state(slug, st)
        return self._send(200, {"ok": True, "pdf_pages": pages_n})


UI_HTML = r"""<!DOCTYPE html><html lang="en"><head><meta charset="utf-8">
<title>BrailleForge</title>
<style>
body{font-family:system-ui,'Segoe UI',sans-serif;margin:0;background:#f4f4f2;color:#1a1a1a}
header{background:#14532d;color:#fff;padding:14px 22px}
header h1{margin:0;font-size:22px} header p{margin:2px 0 0;opacity:.85;font-size:13px}
main{max-width:1180px;margin:0 auto;padding:18px}
.card{background:#fff;border:1px solid #ddd;border-radius:10px;padding:16px;margin-bottom:16px}
h2{margin:0 0 10px;font-size:16px;color:#14532d}
input,select,textarea{font:inherit;padding:6px 8px;border:1px solid #bbb;border-radius:6px}
textarea{width:100%;box-sizing:border-box;font-family:ui-monospace,Menlo,monospace;font-size:13px;line-height:1.5}
button{background:#14532d;color:#fff;border:0;border-radius:6px;padding:7px 14px;cursor:pointer}
button.sec{background:#e7e5e4;color:#1a1a1a}
button:disabled{opacity:.5}
.grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(120px,1fr));gap:10px}
.pg{border:1px solid #ddd;border-radius:8px;padding:6px;text-align:center;background:#fafafa}
.pg img{width:100%;height:110px;object-fit:contain;background:#fff}
.pg select{width:100%;margin-top:4px;font-size:12px}
.pg .bk{font-size:12px;color:#555}
table{border-collapse:collapse;width:100%} td,th{border:1px solid #ccc;padding:5px 8px;font-size:13px}
th{background:#eef4ee;text-align:left}
.pass{color:#14532d;font-weight:700}.fail{color:#b91c1c;font-weight:700}
.audit{display:grid;grid-template-columns:repeat(auto-fill,minmax(320px,1fr));gap:10px}
.acard{border:1px solid #ddd;border-radius:8px;padding:10px;background:#fafafa}
.acard details{margin-top:6px} .acard pre{white-space:pre-wrap;font-size:11px;max-height:220px;overflow:auto}
.warn{background:#fdf6e3;border:1px solid #b45309;border-radius:8px;padding:10px 12px}
.line-row{display:flex;gap:8px;align-items:baseline;font-family:ui-monospace,monospace;font-size:12.5px;padding:1px 0}
.line-row .ln{color:#888;width:34px;text-align:right}
.mut{color:#666;font-size:13px}
.row{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
</style></head><body>
<header><h1>BrailleForge</h1>
<p>Scanned Urdu book &rarr; verified .brf for the HumanWare Brailliant BI 40X. Transcription is done by the operator/agent outside the app &mdash; BrailleForge never invents text.</p></header>
<main>
<div class="card"><h2>Projects</h2>
<div id="plist" class="row"></div>
<hr>
<div class="row">
<input id="np-title" placeholder="Book title" size="34">
<input id="np-author" placeholder="Author" size="26">
<input id="np-pub" placeholder="Publisher" size="22">
<label>Max cells <input id="np-cells" type="number" value="40" style="width:64px"></label>
<label>Mode <select id="np-mode"><option value="urdu-roman">Urdu book &rarr; Roman Urdu</option><option value="arabic-mixed">Arabic book &rarr; Arabic braille (Urdu glosses in Roman)</option></select></label>
<button onclick="createProject()">Create project</button>
</div></div>

<div id="workspace" style="display:none">
<div class="card"><h2 id="ws-title"></h2><div id="ws-meta" class="mut"></div></div>

<div class="card"><h2>1. PDF &amp; Page Mapping</h2>
<div class="row">
<input type="file" id="pdf-file" accept="application/pdf">
<button onclick="uploadPdf()">Upload PDF &amp; render thumbnails</button>
<label>Book page = PDF page &minus; <input id="offset" type="number" value="1" style="width:60px"></label>
<button class="sec" onclick="saveMapping()">Save mapping</button>
<span id="map-msg" class="mut"></span></div>
<div id="pagegrid" class="grid" style="margin-top:12px"></div></div>

<div class="card"><h2>2. Transcription Editor</h2>
<div class="row"><span id="ed-label" class="mut">Select a page from the grid above.</span>
<button onclick="savePage()">Save page</button><span id="ed-msg" class="mut"></span></div>
<p class="mut">Paste or type the page's Roman Urdu lines exactly as printed (one printed line = one line here). Tick a line to mark it as an index (sabak) heading.</p>
<p class="mut"><b>Arabic mode projects:</b> type the page's Arabic lines exactly as printed, with harakat. Wherever the book prints an Urdu word or an Urdu meaning/gloss, write that portion in Roman Urdu wrapped in <b>&#10214;...&#10215;</b> (double square brackets) &mdash; it is encoded with the English braille table, the rest with the Arabic table (ar-ar-g1), in the same file. Example: &#160;<span dir="rtl">&#x646;&#x64E;&#x635;&#x64E;&#x631;&#x64E; &#x64A;&#x64E;&#x646;&#x652;&#x635;&#x64F;&#x631;&#x64F;</span> &#10214;maane: madad karna&#10215;. Do not type tatweel (kashida) &mdash; it is stripped and logged automatically. Characters the Arabic table cannot encode (Quranic dagger alef &#x670;, alef wasla, Urdu-script letters outside the brackets) stop the assembly with a clear error instead of being guessed.</p>
<textarea id="ed-text" rows="16" oninput="renderLineMarks()"></textarea>
<div id="ed-lines" style="margin-top:8px;max-height:260px;overflow:auto"></div></div>

<div class="card"><h2>3. Index (Fehrist) Builder</h2>
<div class="row"><button class="sec" onclick="loadIndex()">Auto-fill from marked headings</button>
<button onclick="saveIndex()">Save index</button>
<button class="sec" onclick="verifyIndex()">Verify against text</button>
<span id="idx-msg" class="mut"></span></div>
<table style="margin-top:10px"><thead><tr><th>Sabak</th><th>Heading (Roman, as printed)</th><th>Book page</th></tr></thead>
<tbody id="idx-body"></tbody></table></div>

<div class="card"><h2>4. Flagged Readings</h2>
<div class="row">
<input id="fl-page" type="number" placeholder="Book page" style="width:90px">
<input id="fl-word" placeholder="Word / span" size="22">
<input id="fl-chosen" placeholder="Chosen reading" size="22">
<input id="fl-reason" placeholder="Reason (e.g. faint harakat)" size="30">
<button class="sec" onclick="addFlag()">Add flag</button></div>
<div id="fl-list" class="mut" style="margin-top:8px"></div></div>

<div class="card"><h2>5. Assemble &amp; Audit</h2>
<div class="row"><button onclick="assemble()">Assemble &amp; Audit</button>
<span id="asm-msg" class="mut"></span></div>
<div id="audits" class="audit" style="margin-top:12px"></div>
<div id="downloads" class="row" style="margin-top:12px"></div></div>

<div class="card"><h2>6. Brailliant BI 40X Transfer Guide</h2>
<div class="warn"><b>Warning:</b> a USB-C cable between the phone/computer and the Brailliant is for
<b>Terminal mode only</b> (TalkBack drives the display). It is <b>not</b> mass storage &mdash; no
"Bi 40x" drive appears in a file manager, and files cannot be copied that way.</div>
<ol>
<li>Copy the <b>.brf</b> file onto a USB pen drive. (WhatsApp labels .brf files as "BIN" &mdash; the real extension is .brf.)</li>
<li>Insert the pen drive into the <b>USB-A port on the left edge</b> of the Brailliant BI 40X.</li>
<li>Open <b>KeyFiles</b>: press <b>Space+D</b> to select the drive, <b>Backspace+Y</b> to copy the file, move to the internal storage, <b>Backspace+V</b> to paste.</li>
<li>Open <b>Victor Reader</b>: press <b>Space+B</b> for the book list, <b>Enter</b> to open the book, and use the thumb keys to move through lines.</li>
<li>To read the phone's screen on the display instead: connect USB-C, open Terminal on the Brailliant, then on the phone go to Settings &rarr; Accessibility &rarr; TalkBack &rarr; Settings &rarr; Braille display &rarr; turn on "Use braille display" and connect.</li>
</ol></div>
</div>
</main>
<script>
let slug=null, curPdf=null, proj=null;
const $=id=>document.getElementById(id);
async function api(method,url,body){const r=await fetch(url,{method,headers:{'Content-Type':'application/json'},body:body?JSON.stringify(body):undefined});const j=await r.json();if(!r.ok)throw new Error(j.error||r.status);return j;}
async function listProjects(){const ps=await api('GET','/api/projects');$('plist').innerHTML=ps.map(p=>
 `<button class="sec" onclick="openProject('${p.slug}')">${p.title} <span class="mut">(${p.pages_with_text}/${p.total_pages||p.pdf_pages||0} pages)</span></button>`).join('')||'<span class="mut">No projects yet.</span>';}
async function createProject(){const s=await api('POST','/api/projects',{title:$('np-title').value,author:$('np-author').value,publisher:$('np-pub').value,max_cells:+$('np-cells').value||40,mode:$('np-mode').value});await listProjects();openProject(s.slug);}
async function openProject(s){slug=s;proj=await api('GET','/api/projects/'+s);$('workspace').style.display='block';
 $('ws-title').textContent=proj.title;$('ws-meta').textContent=`${proj.author||''} · ${proj.publisher||''} · mode ${proj.mode||'urdu-roman'} · max ${proj.max_cells} cells · PDF pages: ${proj.pdf_pages??'not uploaded'}`;
 $('offset').value=proj.offset;renderGrid();renderFlags();loadIndex();}
function bookOf(pdf,role){return role==='BOOK_CONTENT'?(pdf-(proj?proj.offset:1)):null;}
function renderGrid(){const g=$('pagegrid');const keys=Object.keys(proj.pages).sort((a,b)=>a-b);
 g.innerHTML=keys.map(k=>{const p=proj.pages[k];return `<div class="pg"><img src="/api/projects/${slug}/thumb/${k}" onerror="this.style.display='none'">
 <div>PDF ${k}</div><div class="bk">${p.role==='BOOK_CONTENT'?'book page '+(+k-proj.offset):''} · ${p.lines} lines</div>
 <select data-pdf="${k}" class="role-sel">${['FRONT_COVER','TITLE_PAGE','BOOK_CONTENT','BACK_COVER','SKIP'].map(r=>`<option ${r===p.role?'selected':''}>${r}</option>`).join('')}</select>
 <button class="sec" onclick="editPage(${k})">Edit text</button></div>`;}).join('')||'<span class="mut">Upload a PDF to see pages.</span>';}
async function uploadPdf(){const f=$('pdf-file').files[0];if(!f)return alert('Choose a PDF first');
 const fd=new FormData();fd.append('pdf',f);const r=await fetch(`/api/projects/${slug}/pdf`,{method:'POST',body:fd});const j=await r.json();
 if(!r.ok)return alert(j.error);$('map-msg').textContent=`Rendered ${j.pdf_pages} pages.`;openProject(slug);}
async function saveMapping(){const roles={};document.querySelectorAll('.role-sel').forEach(s=>roles[s.dataset.pdf]=s.value);
 await api('POST',`/api/projects/${slug}/mapping`,{offset:+$('offset').value,roles});proj.offset=+$('offset').value;$('map-msg').textContent='Mapping saved.';renderGrid();}
async function editPage(pdf){curPdf=pdf;const p=await api('GET',`/api/projects/${slug}/page/${pdf}`);
 $('ed-label').textContent=`PDF page ${pdf}${p.book_page!=null?' · book page '+p.book_page:''} · role ${p.role}`;
 $('ed-text').value=p.text;window._savedHeadings=p.headings||[];renderLineMarks();}
function renderLineMarks(){const lines=$('ed-text').value.split('\n');const saved=window._savedHeadings||[];
 $('ed-lines').innerHTML=lines.map((l,i)=>`<label class="line-row"><input type="checkbox" class="hd" data-i="${i}" ${saved.includes(i)?'checked':''}><span class="ln">${i+1}</span><span>${l.replace(/</g,'&lt;')||'&nbsp;'}</span></label>`).join('');}
async function savePage(){if(curPdf==null)return;const heads=[...document.querySelectorAll('.hd:checked')].map(c=>+c.dataset.i);
 await api('PUT',`/api/projects/${slug}/page/${curPdf}`,{text:$('ed-text').value,headings:heads});
 window._savedHeadings=heads;$('ed-msg').textContent='Saved.';proj=await api('GET','/api/projects/'+slug);renderGrid();}
function idxRow(e){return `<tr><td>${e.sabak}</td><td><input class="ix-h" value="${(e.heading||'').replace(/"/g,'&quot;')}" size="46"></td><td><input class="ix-p" type="number" value="${e.book_page}" style="width:80px"></td></tr>`;}
async function loadIndex(){const r=await api('GET',`/api/projects/${slug}/index`);$('idx-body').innerHTML=r.entries.map(idxRow).join('');
 $('idx-msg').textContent=`${r.entries.length} entries (${r.source}).`;}
async function saveIndex(){const rows=[...$('idx-body').querySelectorAll('tr')];const entries=rows.map(r=>({heading:r.querySelector('.ix-h').value,book_page:+r.querySelector('.ix-p').value}));
 await api('PUT',`/api/projects/${slug}/index`,{entries});$('idx-msg').textContent='Index saved.';}
async function verifyIndex(){const r=await api('POST',`/api/projects/${slug}/index/verify`);
 $('idx-msg').innerHTML=`Index audit: <span class="${r.passed?'pass':'fail'}">${r.details.verified} verified</span>`;}
function renderFlags(){const fl=(proj&&proj.flags)||[];$('fl-list').innerHTML=fl.length?fl.map(f=>`p.${f.book_page}: <b>${f.word}</b> &rarr; ${f.chosen} <span class="mut">(${f.reason})</span>`).join('<br>'):'No flags yet.';}
async function addFlag(){const r=await api('POST',`/api/projects/${slug}/flags`,{book_page:+$('fl-page').value||'',word:$('fl-word').value,chosen:$('fl-chosen').value,reason:$('fl-reason').value});
 proj.flags=r.flags;renderFlags();}
function auditSummary(a){const d=a.details;try{
 if(a.id===1)return `over limit: ${d.lines_over_limit} · max ${d.max_line_length_observed}/${d.max_cells} cells · token overflows ${d.single_token_overflows}`;
 if(a.id===2)return `verified in text: ${d.verified}`;
 if(a.id===3)return `chunks: ${d.chunks_checked} · known conventions annotated: ${d.known_convention_annotations} · real diffs: ${d.chunks.reduce((s,c)=>s+c.diff_count,0)}`;
 if(a.id===4)return `self-check ${d.self_check.passed?'ok':'FAILED'} · sample byte-for-byte: ${d.sample_reproduction.byte_for_byte}`;
 if(a.id===5)return `pages ${d.book_pages_present} · range ${d.range} · missing: ${d.missing_pages.join(',')||'none'}`;
 if(a.id===6)return `${d.size_bytes} bytes · ${d.total_lines} lines · max ${d.max_line_length} · ASCII ${d.pure_ascii} · fehrist first: ${d.fehrist_is_first}`;
 }catch(e){return '';} return '';}
async function assemble(){$('asm-msg').textContent='Running pipeline...';try{
 const r=await api('POST',`/api/projects/${slug}/assemble`);
 $('asm-msg').innerHTML=`Done: ${r.stats.brf_bytes} bytes, ${r.stats.brf_lines} BRF lines. Overall: <span class="${r.passed_all?'pass':'fail'}">${r.passed_all?'ALL 6 AUDITS PASSED':'QA FAILED'}</span>`;
 $('audits').innerHTML=r.audits.audits.map(a=>`<div class="acard"><b>${a.id}. ${a.name}</b> — <span class="${a.passed?'pass':'fail'}">${a.passed?'PASS':'FAIL'}</span><div class="mut">${auditSummary(a)}</div><details><summary>technical details</summary><pre>${JSON.stringify(a.details,null,1).replace(/</g,'&lt;')}</pre></details></div>`).join('');
 const names=[`${slug}-FULL.brf`,`${slug}-roman.txt`,`${slug}-flagged-readings.csv`,`${slug}-Conversion-Report.html`];
 $('downloads').innerHTML=names.map(n=>`<a href="/api/projects/${slug}/export/${n}"><button class="sec">${n}</button></a>`).join('');
 }catch(e){$('asm-msg').textContent='Error: '+e.message;}}
listProjects();
</script></body></html>"""


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=None,
                    help="default: $PORT when set, else 8765")
    ap.add_argument("--host", default=None,
                    help="default: 0.0.0.0 when $PORT is set (hosted), "
                         "else 127.0.0.1 (local)")
    args = ap.parse_args()
    # Hosted environments (HF Spaces, Render, ...) inject PORT; when it is
    # present the app must listen on it and bind all interfaces. Local runs
    # (./run.sh) keep the historical 127.0.0.1:8765 behaviour.
    port = args.port if args.port is not None \
        else int(os.environ.get("PORT") or 8765)
    host = args.host if args.host is not None \
        else ("0.0.0.0" if os.environ.get("PORT") else "127.0.0.1")
    os.makedirs(DATA, exist_ok=True)
    srv = ThreadingHTTPServer((host, port), Handler)
    print(f"BrailleForge running at http://{host}:{port}/ (data: {DATA})")
    srv.serve_forever()


if __name__ == "__main__":
    main()
