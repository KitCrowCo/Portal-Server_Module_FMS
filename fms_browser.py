# modules/fms/fms_browser.py
"""FMS HTML rendering for the File Browser (List + Photo Gallery), Inspector, Batch Actions, Trash, Rules, Staged Plans, and Inventory views."""
import html, json, hashlib, urllib.parse
from datetime import datetime
from pathlib import Path

INV = None
_P = "/module/fms"
SHOW = 300

def init(inv_mod):
    global INV
    INV = inv_mod

def esc(s) -> str: return html.escape(str(s if s is not None else ""))
def post(_intent: str, **extra) -> str: return f"""hx-post="/im/in" hx-target="body" hx-swap="none" hx-vals="{esc(json.dumps({"type": f"fms_{_intent}", "lvl": 1, **extra}))}" """
def size_str(n: int) -> str: return next(f"{n / 1024 ** i:.1f} {u}" for i, u in ((4, "TB"), (3, "GB"), (2, "MB"), (1, "KB"), (0, "B")) if n >= 1024 ** i or u == "B")
def when_str(t: str) -> str: return (t or "")[:16].replace("T", " ")
def mtime_str(ts: float) -> str: return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")

def _icon(name: str, is_dir: bool) -> str:
    if is_dir: return "&#x1F4C1;"
    ext = Path(name).suffix.lower()
    if ext in INV.IMAGE_EXTS: return "&#x1F5BC;"
    if ext in INV.VIDEO_EXTS: return "&#x1F3AC;"
    if ext in INV.AUDIO_EXTS: return "&#x1F3B5;"
    if ext in INV.ARCH_EXTS: return "&#x1F4E6;"
    if ext in INV.CODE_EXTS: return "&#x1F4BB;"
    if ext in (".md", ".txt", ".pdf"): return "&#x1F4C4;"
    return "&#x1F4CE;"

def _raw_url(sp_id: str, rel: str) -> str: return f"{_P}/raw/{urllib.parse.quote(sp_id, safe='')}/{urllib.parse.quote(rel, safe='/')}"
def _thumb_url(sp_id: str, rel: str) -> str: return f"{_P}/thumb/{urllib.parse.quote(sp_id, safe='')}/{urllib.parse.quote(rel, safe='/')}"
def _dl_url(sp_id: str, rel: str) -> str: return f"{_P}/download/{urllib.parse.quote(sp_id, safe='')}/{urllib.parse.quote(rel, safe='/')}"

def ensure_thumb(src: Path) -> Path:
    """Generates and caches a 220px JPEG thumbnail (EXIF-rotated) under data/fms/thumbs/."""
    st = src.stat()
    key = hashlib.sha1(f"{src.resolve()}|{st.st_size}|{st.st_mtime_ns}".encode()).hexdigest()[:16]
    out = INV.DATA / "thumbs" / f"{key}.jpg"
    if out.exists(): return out
    out.parent.mkdir(parents=True, exist_ok=True)
    from PIL import Image, ImageOps
    with Image.open(src) as im:
        im = ImageOps.exif_transpose(im)
        if im.mode not in ("RGB", "L"): im = im.convert("RGB")
        im.thumbnail((240, 240))
        im.save(out, format="JPEG", quality=82)
    return out

def _image_meta(src: Path) -> str:
    try:
        from PIL import Image
        with Image.open(src) as im:
            w, h = im.size
            ex = im.getexif()
            dt = ex.get(36867) or ex.get(306) or ""
            cam = " ".join(str(x).strip() for x in (ex.get(271), ex.get(272)) if x)
            parts = [f"{w}x{h} px", *([f"taken {dt}"] if dt else []), *([cam] if cam else [])]
            return " &#xB7; ".join(parts)
    except Exception:
        return ""

# --- File Browser (List + Photo Gallery + Batch Operations) ---

def _list_entries(sp: dict, subpath: str, q: str = "", kind: str = "all", sort_by: str = "name") -> list:
    d = INV.safe_path(sp, subpath)
    if not d.is_dir(): return []
    ql = (q or "").strip().lower()
    rows = []
    for p in d.iterdir():
        if p.name == INV.TRASH_DIR or p.name.startswith("."): continue
        try: st = p.stat()
        except OSError: continue
        is_dir = p.is_dir()
        if ql and ql not in p.name.lower(): continue
        ext = p.suffix.lower()
        if not is_dir and kind != "all":
            if kind == "images" and ext not in INV.IMAGE_EXTS: continue
            if kind == "media" and ext not in (INV.IMAGE_EXTS | INV.VIDEO_EXTS | INV.AUDIO_EXTS): continue
            if kind == "docs" and ext not in INV.DOC_EXTS: continue
            if kind == "archives" and ext not in INV.ARCH_EXTS: continue
        rel = p.relative_to(sp["path"].resolve()).as_posix()
        rows.append({"name": p.name, "rel": rel, "is_dir": is_dir, "size": 0 if is_dir else st.st_size, "mtime": st.st_mtime, "ext": ext})
    if sort_by == "size": rows.sort(key=lambda r: (not r["is_dir"], -r["size"], r["name"].lower()))
    elif sort_by == "mtime": rows.sort(key=lambda r: (not r["is_dir"], -r["mtime"], r["name"].lower()))
    else: rows.sort(key=lambda r: (not r["is_dir"], r["name"].lower()))
    return rows

def _crumbs(sp: dict, subpath: str, mode: str) -> str:
    parts = [p for p in str(subpath or "").strip("/").split("/") if p]
    out = [f"""<button type="button" class="cm-qbtn" {post("view", view="browse", space=sp["id"], path="", mode=mode)}><b>{esc(sp["label"])}</b></button>"""]
    cur = []
    for part in parts:
        cur.append(part)
        out.append(f"""<span class="status-label">/</span><button type="button" class="cm-qbtn" {post("view", view="browse", space=sp["id"], path="/".join(cur), mode=mode)}>{esc(part)}</button>""")
    return "".join(out)

def browse_html(sp: dict, all_spaces: list, subpath: str = "", mode: str = "list", q: str = "", kind: str = "all", sort_by: str = "name", note: str = "") -> str:
    entries = _list_entries(sp, subpath, q, kind, sort_by)
    wr = bool(sp.get("writable"))
    mode_btn = lambda m, lbl: f"""<button type="button" class="ui-btn" style="padding:.22rem .55rem;{"background:var(--accent_dim);border-color:var(--accent);color:var(--accent)" if mode == m else "opacity:.78"}" {post("view", view="browse", space=sp["id"], path=subpath, mode=m, q=q, kind=kind, sort=sort_by)}>{lbl}</button>"""
    hdr = f"""<div class="row" style="flex-wrap:wrap;gap:.35rem;margin-bottom:.4rem">
        <div class="row grow" style="gap:.15rem;flex-wrap:wrap">{_crumbs(sp, subpath, mode)}<span class="chip mono" style="margin-left:.3rem">{esc(sp["sub"])}</span><span class="chip">{esc(sp["mode"])}</span></div>
        {mode_btn("list", "&#x2630; List")}{mode_btn("gallery", "&#x25A6; Gallery")}
        <button type="button" class="ui-btn" style="padding:.22rem .55rem" {post("view", view="root", root=sp["scan_key"], space=sp["id"])}>Inventory &amp; Scans</button>
    </div>"""

    flt = f"""<form class="row" style="flex-wrap:wrap;gap:.3rem;margin-bottom:.45rem" {post("view", view="browse", space=sp["id"], path=subpath, mode=mode)} hx-include="this">
        <input name="q" value="{esc(q)}" class="module-select grow" placeholder="Filter in this folder..." style="min-width:10rem">
        <select name="kind" class="module-select" style="width:auto">{"".join(f'<option value="{v}"{" selected" if kind == v else ""}>{lbl}</option>' for v, lbl in (("all", "All files"), ("images", "Images"), ("media", "All media"), ("docs", "Documents"), ("archives", "Archives")))}</select>
        <select name="sort" class="module-select" style="width:auto">{"".join(f'<option value="{v}"{" selected" if sort_by == v else ""}>{lbl}</option>' for v, lbl in (("name", "Sort: Name"), ("mtime", "Sort: Modified"), ("size", "Sort: Size")))}</select>
        <button type="submit" class="ui-btn" style="padding:.22rem .6rem">Apply</button>
    </form>"""

    create_bar = ""
    if wr:
        create_bar = f"""<details style="margin-bottom:.45rem"><summary class="status-label" style="cursor:pointer">&#x2795; Upload files / folder, or create new folder / file</summary>
            <div class="col" style="gap:.4rem;padding:.45rem;border:var(--border-thick) solid var(--border);border-radius:var(--radius);margin-top:.25rem">
                <form hx-post="{_P}/upload" hx-encoding="multipart/form-data" hx-target="#fms-main" hx-swap="innerHTML" class="row" style="flex-wrap:wrap;gap:.35rem">
                    <input type="hidden" name="space" value="{esc(sp["id"])}"><input type="hidden" name="path" value="{esc(subpath)}"><input type="hidden" name="mode" value="{esc(mode)}">
                    <input type="hidden" name="rel_paths" id="fms-up-rels" value="[]">
                    <input type="file" name="files" id="fms-up-files" multiple class="module-select grow" onchange="fmsUpRels(this, 'fms-up-rels')">
                    <button type="submit" class="ui-btn">Upload files</button>
                </form>
                <form hx-post="{_P}/upload" hx-encoding="multipart/form-data" hx-target="#fms-main" hx-swap="innerHTML" class="row" style="flex-wrap:wrap;gap:.35rem">
                    <input type="hidden" name="space" value="{esc(sp["id"])}"><input type="hidden" name="path" value="{esc(subpath)}"><input type="hidden" name="mode" value="{esc(mode)}">
                    <input type="hidden" name="rel_paths" id="fms-up-dir-rels" value="[]">
                    <input type="file" name="files" webkitdirectory multiple class="module-select grow" onchange="fmsUpRels(this, 'fms-up-dir-rels')">
                    <button type="submit" class="ui-btn">Upload folder</button>
                </form>
                <form class="row" style="flex-wrap:wrap;gap:.35rem" {post("mkdir", space=sp["id"], path=subpath, mode=mode)} hx-include="this">
                    <input name="name" class="module-select grow" placeholder="New folder name" required><button type="submit" class="ui-btn">New folder</button>
                </form>
                <form class="row" style="flex-wrap:wrap;gap:.35rem" {post("newfile", space=sp["id"], path=subpath, mode=mode)} hx-include="this">
                    <input name="name" class="module-select grow" placeholder="New file name (e.g. notes.md)" required><button type="submit" class="ui-btn">New file</button>
                </form>
            </div></details>"""

    wr_spaces = [s for s in all_spaces if s.get("writable")]
    dst_opts = "".join(f"""<option value="{esc(s["id"])}"{" selected" if s["id"] == sp["id"] else ""}>{esc(s["label"])} ({esc(s["sub"])})</option>""" for s in wr_spaces)
    batch_bar = f"""<div class="row" style="flex-wrap:wrap;gap:.3rem;padding:.35rem .5rem;border:var(--border-thick) solid var(--border);border-radius:var(--radius);margin-bottom:.45rem;background:var(--bg_panel)">
        <span class="status-label">Selected:</span>
        <button type="button" class="cm-qbtn" onclick="fmsSelAll(true)">All</button>
        <button type="button" class="cm-qbtn" onclick="fmsSelAll(false)">None</button>
        {f'<select name="dst_space" class="module-select" style="width:auto">{dst_opts}</select><input name="dst_dir" class="module-select" style="width:11rem" placeholder="dest folder (blank=root)">' if wr_spaces else ''}
        {f'<button type="button" class="ui-btn" style="padding:.2rem .55rem" {post("batch_stage", space=sp["id"], path=subpath, mode=mode, action="copy")} hx-include="#fms-batch-form">Stage Copy</button>' if wr_spaces else ''}
        {f'<button type="button" class="ui-btn" style="padding:.2rem .55rem" {post("batch_stage", space=sp["id"], path=subpath, mode=mode, action="move")} hx-include="#fms-batch-form">Stage Move</button>' if wr and wr_spaces else ''}
        <button type="submit" formaction="{_P}/download_zip" formmethod="post" class="ui-btn" style="padding:.2rem .55rem">&#x2B07; ZIP</button>
        {f'<button type="button" class="ui-btn" style="padding:.2rem .55rem;color:#ff6b6b" {post("batch_trash", space=sp["id"], path=subpath, mode=mode)} hx-include="#fms-batch-form" hx-confirm="Move selected item(s) to reversible Trash?">Trash</button>' if wr else ''}
    </div>""" if entries else ""

    if mode == "gallery":
        cards = []
        for r in entries[:SHOW]:
            cb = f"""<input type="checkbox" name="items" value="{esc(r["rel"])}" class="fms-cb" onclick="event.stopPropagation()">"""
            if r["is_dir"]:
                cards.append(f"""<div class="fms-card fms-dir" {post("view", view="browse", space=sp["id"], path=r["rel"], mode="gallery")}>{cb}<div class="fms-thumb">&#x1F4C1;</div><div class="fms-cname" title="{esc(r["name"])}">{esc(r["name"])}</div></div>""")
            elif r["ext"] in INV.IMAGE_EXTS:
                thumb = _raw_url(sp["id"], r["rel"]) if r["ext"] == ".svg" else _thumb_url(sp["id"], r["rel"])
                cards.append(f"""<div class="fms-card" {post("view", view="preview", space=sp["id"], path=r["rel"], back_path=subpath, mode="gallery")}>{cb}<div class="fms-thumb"><img loading="lazy" src="{thumb}" alt="{esc(r["name"])}"></div><div class="fms-cname" title="{esc(r["name"])}">{esc(r["name"])}</div><div class="status-label" style="font-size:.65rem;padding:0 .3rem .25rem">{size_str(r["size"])}</div></div>""")
            else:
                cards.append(f"""<div class="fms-card" {post("view", view="preview", space=sp["id"], path=r["rel"], back_path=subpath, mode="gallery")}>{cb}<div class="fms-thumb" style="font-size:2rem">{_icon(r["name"], False)}</div><div class="fms-cname" title="{esc(r["name"])}">{esc(r["name"])}</div><div class="status-label" style="font-size:.65rem;padding:0 .3rem .25rem">{size_str(r["size"])}</div></div>""")
        body = f"""<div class="fms-grid">{"".join(cards)}</div>""" if cards else """<div class="list-empty">This folder is empty.</div>"""
    else:
        trs = []
        for r in entries[:SHOW]:
            cb = f"""<input type="checkbox" name="items" value="{esc(r["rel"])}" class="fms-cb">"""
            open_act = post("view", view="browse", space=sp["id"], path=r["rel"], mode="list") if r["is_dir"] else post("view", view="preview", space=sp["id"], path=r["rel"], back_path=subpath, mode="list")
            acts = "" if r["is_dir"] else f"""<a class="cm-qbtn" href="{_dl_url(sp["id"], r["rel"])}" title="Download">&#x2B07;</a>"""
            if wr:
                acts += f"""<button type="button" class="cm-qbtn" style="color:#ff6b6b" title="Move to Trash" {post("trash_one", space=sp["id"], item=r["rel"], path=subpath, mode=mode)} hx-confirm="Move {esc(r["name"])} to reversible Trash?">&#x2715;</button>"""
            trs.append(f"""<tr><td style="width:1.6rem">{cb}</td><td><span class="fms-link" {open_act}>{_icon(r["name"], r["is_dir"])} {esc(r["name"])}</span></td><td>{"-" if r["is_dir"] else size_str(r["size"])}</td><td class="status-label">{mtime_str(r["mtime"])}</td><td style="white-space:nowrap">{acts}</td></tr>""")
        body = f"""<table class="data-table"><thead><tr><th></th><th>Name</th><th>Size</th><th>Modified</th><th></th></tr></thead><tbody>{"".join(trs) or '<tr><td colspan="5" class="list-empty">This folder is empty.</td></tr>'}</tbody></table>"""
    more = f"""<div class="status-label">Showing first {SHOW} of {len(entries)} items. Use the filter box above to narrow results.</div>""" if len(entries) > SHOW else ""
    note_html = f"""<div class="info-bar" style="margin-bottom:.4rem">{note}</div>""" if note else ""
    return f"""{hdr}{note_html}{flt}{create_bar}<form id="fms-batch-form" method="post"><input type="hidden" name="space" value="{esc(sp["id"])}">{batch_bar}{body}</form>{more}"""

# --- File Inspector / Preview / Quick Edit ---

def preview_html(sp: dict, rel: str, back_path: str = "", mode: str = "list", editing: bool = False, note: str = "") -> str:
    p = INV.safe_path(sp, rel)
    if not p.is_file(): return f"""<div class="err-box">File not found: {esc(rel)}</div>"""
    st, ext, wr = p.stat(), p.suffix.lower(), bool(sp.get("writable"))
    parent_dir = back_path or ("" if p.parent == sp["path"].resolve() else p.parent.relative_to(sp["path"].resolve()).as_posix())
    # Sibling navigation for photos/files
    sibs = [r["rel"] for r in _list_entries(sp, parent_dir) if not r["is_dir"] and (ext not in INV.IMAGE_EXTS or r["ext"] in INV.IMAGE_EXTS)]
    idx = sibs.index(rel) if rel in sibs else -1
    nav = ""
    if idx > 0: nav += f"""<button type="button" class="ui-btn" style="padding:.2rem .55rem" {post("view", view="preview", space=sp["id"], path=sibs[idx - 1], back_path=parent_dir, mode=mode)}>&#x2190; Prev</button>"""
    if 0 <= idx < len(sibs) - 1: nav += f"""<button type="button" class="ui-btn" style="padding:.2rem .55rem" {post("view", view="preview", space=sp["id"], path=sibs[idx + 1], back_path=parent_dir, mode=mode)}>Next &#x2192;</button>"""

    raw_u = _raw_url(sp["id"], rel)
    extra_meta = _image_meta(p) if ext in INV.IMAGE_EXTS else ""
    is_text = ext in (INV.CODE_EXTS | {".md", ".txt", ".csv", ".log", ".ini", ".cfg", ".xml", ".svg"}) and st.st_size <= 2_000_000

    rename_bar = f"""<form class="row" style="gap:.3rem;margin:.35rem 0" {post("rename", space=sp["id"], item=rel, back_path=parent_dir, mode=mode)} hx-include="this">
        <input name="new_name" value="{esc(p.name)}" class="module-select grow" style="max-width:24rem">
        <button type="submit" class="ui-btn" style="padding:.22rem .6rem">Rename</button>
        <button type="button" class="ui-btn" style="padding:.22rem .6rem;color:#ff6b6b" {post("trash_one", space=sp["id"], item=rel, path=parent_dir, mode=mode)} hx-confirm="Move {esc(p.name)} to reversible Trash?">Trash</button>
    </form>""" if wr else ""

    edit_btn = f"""<button type="button" class="ui-btn" style="padding:.2rem .55rem" {post("view", view="preview", space=sp["id"], path=rel, back_path=parent_dir, mode=mode, edit="1")}>Edit</button>""" if (wr and is_text and not editing) else ""
    hdr = f"""<div class="row" style="flex-wrap:wrap;gap:.35rem;margin-bottom:.35rem">
        <button type="button" class="ui-btn" style="padding:.2rem .55rem" {post("view", view="browse", space=sp["id"], path=parent_dir, mode=mode)}>&#x2190; Folder</button>
        <b class="mono grow">{esc(rel)}</b>{nav}{edit_btn}
        <a class="ui-btn" style="padding:.2rem .55rem" href="{_dl_url(sp["id"], rel)}">&#x2B07; Download</a>
    </div>
    <div class="info-bar" style="margin-bottom:.4rem">{esc(sp["label"])} &#xB7; {size_str(st.st_size)} &#xB7; {mtime_str(st.st_mtime)}{f" &#xB7; {extra_meta}" if extra_meta else ""}</div>
    {f'<div class="info-bar" style="margin-bottom:.4rem">{note}</div>' if note else ""}{rename_bar}"""

    if ext in INV.IMAGE_EXTS and not editing:
        body = f"""<div style="text-align:center;padding:.5rem;background:var(--bg);border-radius:var(--radius)"><img src="{raw_u}" alt="{esc(p.name)}" style="max-width:100%;max-height:72vh;object-fit:contain;border-radius:var(--radius)"></div>"""
    elif ext in INV.VIDEO_EXTS:
        body = f"""<video src="{raw_u}" controls style="max-width:100%;max-height:70vh;border-radius:var(--radius)"></video>"""
    elif ext in INV.AUDIO_EXTS:
        body = f"""<audio src="{raw_u}" controls style="width:100%;margin-top:.5rem"></audio>"""
    elif ext == ".pdf":
        body = f"""<iframe src="{raw_u}" style="width:100%;height:72vh;border:var(--border-thick) solid var(--border);border-radius:var(--radius)"></iframe>"""
    elif is_text:
        txt = p.read_text(encoding="utf-8", errors="replace")
        if editing and wr:
            body = f"""<form {post("save_text", space=sp["id"], item=rel, back_path=parent_dir, mode=mode)} hx-include="this">
                <textarea name="text" class="cm-input mono" rows="22" style="width:100%">{esc(txt)}</textarea>
                <div class="row" style="gap:.35rem;margin-top:.35rem"><button type="submit" class="ui-btn">Save</button>
                <button type="button" class="ui-btn" {post("view", view="preview", space=sp["id"], path=rel, back_path=parent_dir, mode=mode)}>Cancel</button></div></form>"""
        else:
            body = f"""<pre class="quote-block mono" style="white-space:pre-wrap;max-height:70vh;overflow:auto">{esc(txt)}</pre>"""
    else:
        body = f"""<div class="status-label">Binary file ({size_str(st.st_size)}). Use Download above to save a copy.</div>"""
    return hdr + body

# --- Staged Plans UI ---

def plans_html(username: str, active_pid: str = "", note: str = "") -> str:
    ps = INV.list_plans(username)
    note_html = f"""<div class="info-bar" style="margin-bottom:.4rem">{note}</div>""" if note else ""
    if active_pid:
        plan = INV.load_plan(username, active_pid)
        j = INV._PLAN_JOBS.get(active_pid)
        prog = f"""<div class="info-bar row">&#x25CC; Applying: {j["done"]}/{j["total"]} done{f', {j["failed"]} failed' if j["failed"] else ''}<span class="grow"></span><button type="button" class="ui-btn" {post("plan_stop", pid=active_pid)}>Stop</button></div><div {post("plan_poll", pid=active_pid)} hx-trigger="load delay:1s"></div>""" if j else ""
        ops = plan.get("ops") or []
        rows = "".join(f"""<tr><td><span class="chip">{esc(o["action"])}</span></td><td class="mono">{esc(o["src_space"])}/{esc(o["src"])}</td><td class="mono">{esc(f'{o.get("dst_space", o["src_space"])}/{o["dst"]}') if o.get("dst") else "(Trash)"}</td><td>{size_str(int(o.get("size") or 0))}</td><td class="status-label">{esc(o.get("why") or "")}</td></tr>""" for o in ops[:SHOW])
        errs = "".join(f"""<div class="status-label mono" style="color:#ff6b6b">{esc(e)}</div>""" for e in (plan.get("errors") or [])[:20])
        apply_btn = f"""<button type="button" class="ui-btn" {post("plan_apply", pid=active_pid)} hx-confirm="Apply this staged plan ({len(ops)} operation(s), {size_str(plan.get('total_bytes', 0))})?">Apply Plan</button>""" if plan["state"] in ("staged", "stopped") and ops and not j else ""
        del_btn = f"""<button type="button" class="ui-btn" style="color:#ff6b6b" {post("plan_del", pid=active_pid)} hx-confirm="Delete this staged plan record?">Discard</button>""" if not j else ""
        return f"""<div class="row" style="flex-wrap:wrap;gap:.35rem;margin-bottom:.4rem"><button type="button" class="ui-btn" {post("view", view="plans")}>&#x2190; All Plans</button><span class="form-title grow">{esc(plan["title"])}</span><span class="chip">{esc(plan["state"])}</span>{apply_btn}{del_btn}</div>
            {note_html}<div class="info-bar" style="margin-bottom:.4rem">{len(ops)} operation(s) &#xB7; {size_str(plan.get("total_bytes", 0))} &#xB7; {esc(plan.get("about") or "")}</div>
            <div id="fms-plan-prog">{prog}</div>{f'<div class="err-box">{errs}</div>' if errs else ''}
            <table class="data-table"><thead><tr><th>Action</th><th>Source</th><th>Destination</th><th>Size</th><th>Why</th></tr></thead><tbody>{rows or '<tr><td colspan="5" class="list-empty">Nothing to do (already organized / in sync).</td></tr>'}</tbody></table>
            {f'<div class="status-label">Showing first {SHOW} of {len(ops)} operations.</div>' if len(ops) > SHOW else ''}"""
    rows = "".join(f"""<tr><td><b>{esc(p["title"])}</b><div class="status-label">{esc(p.get("about") or "")}</div></td><td>{len(p.get("ops") or [])}</td><td>{size_str(p.get("total_bytes", 0))}</td><td><span class="chip">{esc(p["state"])}</span></td><td><button type="button" class="cm-qbtn" {post("view", view="plans", pid=p["id"])}>Open</button></td></tr>""" for p in ps)
    return f"""<div class="row" style="margin-bottom:.4rem"><span class="form-title grow">Staged Plans</span><span class="status-label">Preview every batch move, copy, dedupe, or backup before anything changes on disk.</span></div>{note_html}
        <table class="data-table"><thead><tr><th>Plan</th><th>Ops</th><th>Size</th><th>State</th><th></th></tr></thead><tbody>{rows or '<tr><td colspan="5" class="list-empty">No staged plans yet. Select files in a Drive or run a Rule under Organize &amp; Rules.</td></tr>'}</tbody></table>"""

# --- Organize & Rules UI ---

def rules_html(username: str, spaces: list, note: str = "") -> str:
    rs = INV.list_rules(username)
    sp_opts = "".join(f"""<option value="{esc(s["id"])}">{esc(s["label"])} ({esc(s["sub"])})</option>""" for s in spaces)
    wr_opts = "".join(f"""<option value="{esc(s["id"])}">{esc(s["label"])} ({esc(s["sub"])})</option>""" for s in spaces if s.get("writable"))
    rows = "".join(f"""<div class="list-row row" style="flex-wrap:wrap;gap:.35rem"><b class="grow">{esc(r.get("name") or r["id"])}</b><span class="chip">{esc(r["kind"])}</span><span class="chip">{esc(r.get("action", "move"))}</span><span class="status-label mono">{esc(r["src_space"])}/{esc(r.get("src_sub", ""))} &#x2192; {esc(r.get("dst_space", r["src_space"]))}/{esc(r.get("dst_sub", ""))}</span><button type="button" class="ui-btn" style="padding:.2rem .55rem" {post("rule_preview", rid=r["id"])}>Preview Plan</button><button type="button" class="cm-qbtn" style="color:#ff6b6b" {post("rule_del", rid=r["id"])} hx-confirm="Delete this saved rule?">&#x2715;</button></div>""" for r in rs)
    return f"""<div class="row" style="margin-bottom:.4rem"><span class="form-title grow">Organize &amp; Rules</span><span class="status-label">Rules always generate a Staged Plan first - nothing moves until you click Apply.</span></div>
        {f'<div class="info-bar" style="margin-bottom:.4rem">{note}</div>' if note else ''}
        <form class="col" style="gap:.45rem;padding:.6rem;border:var(--border-thick) solid var(--border);border-radius:var(--radius);margin-bottom:.75rem" {post("rule_save")} hx-include="this">
            <b>New Organization Rule</b>
            <div class="row" style="flex-wrap:wrap;gap:.4rem">
                <input name="name" class="module-select grow" placeholder="Rule name (e.g. Sort Photos by Year/Month)" required>
                <select name="kind" class="module-select" style="width:auto"><option value="photo_date">Photo / Video Date Organizer (EXIF / YYYY/MM)</option><option value="by_type">File Type Sorter (Images, Docs, Video...)</option></select>
                <select name="action" class="module-select" style="width:auto"><option value="move">Move</option><option value="copy">Copy (keep originals)</option></select>
            </div>
            <div class="row" style="flex-wrap:wrap;gap:.4rem">
                <label class="status-label">From<select name="src_space" class="module-select">{sp_opts}</select></label>
                <label class="status-label">Subfolder<input name="src_sub" class="module-select" placeholder="(root or e.g. inbox)"></label>
                <label class="status-label">To<select name="dst_space" class="module-select">{wr_opts or sp_opts}</select></label>
                <label class="status-label">Dest prefix<input name="dst_sub" class="module-select" placeholder="e.g. Photos"></label>
            </div>
            <div class="row" style="gap:.4rem"><button type="submit" class="ui-btn">Save &amp; Preview Plan</button></div>
        </form>
        <b>Saved Rules ({len(rs)})</b>{rows or '<div class="list-empty">No saved rules yet.</div>'}"""

# --- Trash UI ---

def trash_html(spaces: list, active_space_id: str = "", note: str = "") -> str:
    wr_spaces = [s for s in spaces if s.get("writable")]
    sp = next((s for s in wr_spaces if s["id"] == active_space_id), wr_spaces[0] if wr_spaces else None)
    if not sp: return """<div class="list-empty">No writable drives available.</div>"""
    tabs = "".join(f"""<button type="button" class="ui-btn" style="padding:.2rem .55rem;{"background:var(--accent_dim);border-color:var(--accent);color:var(--accent)" if s["id"] == sp["id"] else "opacity:.78"}" {post("view", view="trash", space=s["id"])}>{esc(s["label"])}</button>""" for s in wr_spaces)
    items = INV.list_trash(sp)
    total = sum(int(i.get("size") or 0) for i in items)
    empty_btn = f"""<button type="button" class="ui-btn" style="color:#ff6b6b" {post("trash_purge", space=sp["id"])} hx-confirm="Permanently delete all {len(items)} item(s) ({size_str(total)}) in {esc(sp['label'])} Trash?">Empty Trash</button>""" if items else ""
    rows = "".join(f"""<tr><td class="mono">{esc(i["orig"])}</td><td>{size_str(int(i.get("size") or 0))}</td><td class="status-label">{when_str(i.get("at", ""))}</td><td style="white-space:nowrap"><button type="button" class="ui-btn" style="padding:.15rem .45rem" {post("trash_restore", space=sp["id"], tid=i["id"])}>Restore</button> <button type="button" class="cm-qbtn" style="color:#ff6b6b" {post("trash_purge", space=sp["id"], tid=i["id"])} hx-confirm="Permanently delete {esc(i['orig'])}?">&#x2715;</button></td></tr>""" for i in items)
    return f"""<div class="row" style="flex-wrap:wrap;gap:.35rem;margin-bottom:.4rem"><span class="form-title grow">Trash</span>{tabs}{empty_btn}</div>
        {f'<div class="info-bar" style="margin-bottom:.4rem">{note}</div>' if note else ''}
        <div class="info-bar" style="margin-bottom:.4rem">{len(items)} item(s) in {esc(sp["label"])} Trash &#xB7; {size_str(total)} recoverable</div>
        <table class="data-table"><thead><tr><th>Original path</th><th>Size</th><th>Trashed</th><th></th></tr></thead><tbody>{rows or '<tr><td colspan="4" class="list-empty">Trash is empty.</td></tr>'}</tbody></table>"""

# --- Inventory, Scans, Compare & Duplicates UI ---

def ref_options(spaces: list, is_admin: bool, cur: str = "") -> str:
    opts = []
    for sp in spaces:
        for s in INV.scans(sp["scan_key"]):
            if s["state"] == "done":
                opts.append((f"""{sp["scan_key"]}|{s["sid"]}""", f"""{sp["label"]} - {when_str(s["started"])} ({"full" if s["full"] else "quick"}, {s.get("files", "?")} files)"""))
    if is_admin:
        opts += [(f"@imported|{f.name[:-9]}", f"imported: {f.name[:-9]}") for f in sorted((INV.DATA / "imported").glob("*.jsonl.gz"))]
    return "".join(f"""<option value="{esc(v)}"{" selected" if v == cur else ""}>{esc(t)}</option>""" for v, t in opts)

def progress_html(scan_key: str) -> str:
    j = INV._JOBS.get(scan_key)
    if not j: return ""
    return f"""<div class="info-bar row">&#x25CC; scanning: {j["files"]} files, {size_str(j["bytes"])}{f', {j["hashed"]} hashed, {j["reused"]} hashes reused' if j["hashed"] or j["reused"] else ""}{f', {len(j["errors"])} unreadable' if j["errors"] else ""}
        <span class="grow"></span><button class="ui-btn" {post("stop", root=scan_key)}>Stop</button></div><div {post("poll", root=scan_key)} hx-trigger="load delay:2s"></div>"""

def root_html(sp: dict) -> str:
    rk, ss = sp["scan_key"], INV.scans(sp["scan_key"])
    stopped = next((s for s in ss if s["state"] == "stopped"), None)
    cont = f"""<button class="ui-btn" {post("scan", root=rk, space=sp["id"], sid=stopped["sid"])}>Continue</button>""" if stopped and rk not in INV._JOBS else ""
    start = "" if rk in INV._JOBS else f"""<button class="ui-btn" {post("scan", root=rk, space=sp["id"], full=0)}>Quick scan</button><button class="ui-btn" {post("scan", root=rk, space=sp["id"], full=1)} title="SHA-256 of every new or changed file">Full scan</button>"""
    rows = "".join(f"""<tr><td>{when_str(s["started"])}</td><td>{"full" if s["full"] else "quick"}</td><td>{s.get("files", "")}</td><td>{size_str(s.get("bytes", 0))}</td><td>{esc(s["state"])}{f' ({s["error_count"]} unreadable)' if s.get("error_count") else ""}</td><td>{f'<button class="cm-qbtn" {post("view", view="scan", root=rk, sid=s["sid"])}>Open</button>' if s["state"] == "done" else ""}</td></tr>""" for s in ss)
    return f"""<div class="row" style="flex-wrap:wrap;gap:.35rem;margin-bottom:.4rem"><button class="ui-btn" {post("view", view="browse", space=sp["id"], path="")}>&#x2190; Browse</button><span class="form-title">{esc(sp["label"])}</span><span class="status-label mono grow">{esc(sp["sub"])}</span>{start}{cont}</div>
        <div id="fms-progress">{progress_html(rk)}</div>
        <table class="data-table"><thead><tr><th>Started</th><th>Kind</th><th>Files</th><th>Size</th><th>State</th><th></th></tr></thead><tbody>{rows or '<tr><td colspan="6" class="list-empty">No scans yet.</td></tr>'}</tbody></table>"""

def scan_html(scan_key: str, sid: str, spaces: list, is_admin: bool) -> str:
    s = INV.scan_meta(scan_key, sid)
    sp = next((x for x in spaces if x["scan_key"] == scan_key), None)
    lbl = sp["label"] if sp else scan_key
    ss = [x for x in INV.scans(scan_key) if x["state"] == "done"] if scan_key != "@imported" else []
    prev = next((x for x in ss if x["started"] < s["started"]), None)
    since = f"""<button class="ui-btn" {post("view", view="compare", a=f"{scan_key}|{prev['sid']}", b=f"{scan_key}|{sid}", by="path")}>Changes since {when_str(prev["started"])}</button>""" if prev else ""
    errs = "".join(f"""<div class="status-label mono">{esc(e)}</div>""" for e in s.get("errors", []))
    return f"""<div class="row" style="flex-wrap:wrap;gap:.35rem;margin-bottom:.4rem"><button class="ui-btn" {post("view", view="root", root=scan_key) if scan_key != "@imported" else post("view", view="imported")}>&#x2190; Back</button><span class="form-title grow">{esc(lbl)} - {when_str(s["started"]) or sid}</span></div>
        <div class="info-bar row" style="margin-bottom:.4rem">{s.get("files", "?")} files &#xB7; {size_str(s.get("bytes", 0))} &#xB7; {"full (SHA-256)" if s["full"] else "quick"}{f' &#xB7; {s.get("hashed", 0)} hashed, {s.get("reused", 0)} reused' if s["full"] else ""}</div>
        <div class="row" style="flex-wrap:wrap;gap:.35rem;margin-bottom:.45rem">{since}<button class="ui-btn" {post("view", view="dups", root=scan_key, sid=sid)}>Duplicates</button><a class="ui-btn" href="{_P}/export/{esc(scan_key)}/{esc(sid)}" download>&#x2B07; Export manifest</a>
        {f'<button class="ui-btn" style="color:#ff5f5f" {post("forget", root=scan_key, sid=sid)} hx-confirm="Delete this scan record? Files are not touched.">Delete scan record</button>' if scan_key != "@imported" else ""}</div>
        <form class="row" style="flex-wrap:wrap;gap:.35rem" {post("view", view="compare", b=f"{scan_key}|{sid}")} hx-include="this"><span class="status-label">Compare with</span><select name="a" class="module-select grow">{ref_options(spaces, is_admin)}</select>
        <select name="by" class="module-select" style="width:auto"><option value="path">by path</option><option value="content">by content</option></select><button type="submit" class="ui-btn">Compare</button></form>
        {f'<details class="sec"><summary>Unreadable ({s["error_count"]}, first 20)</summary>{errs}</details>' if errs else ""}"""

def _rows(paths: list, m: dict, fmt=None) -> str:
    out = "".join(f"""<div class="list-row row"><span class="mono grow">{esc(fmt(p) if fmt else p)}</span><span class="status-label">{size_str(m[p if isinstance(p, str) else p[0]][0])}</span></div>""" for p in paths[:SHOW])
    return out + (f"""<div class="status-label">... and {len(paths) - SHOW} more (download CSV for all)</div>""" if len(paths) > SHOW else "") or """<div class="list-empty">None.</div>"""

def compare_html(a_ref: str, b_ref: str, by: str, spaces: list) -> str:
    (ra, sa), (rb, sb) = tuple(a_ref.split("|", 1)), tuple(b_ref.split("|", 1))
    a, b = INV.manifest(ra, sa), INV.manifest(rb, sb)
    c = INV.compare(a, b, by)
    sp_a, sp_b = next((x for x in spaces if x["scan_key"] == ra), None), next((x for x in spaces if x["scan_key"] == rb), None)
    lbl = lambda r, s, sp: f"""{sp["label"] if sp else r} {when_str(INV.scan_meta(r, s).get("started")) or s}"""
    weak = "" if INV.exact(a, b) else """<div class="status-label">Content matched by name &amp; size (run Full scan on both sides for exact SHA-256).</div>"""
    sync_btn = f"""<button type="button" class="ui-btn" {post("stage_backup", a=a_ref, b=b_ref, by=by)}>Stage Copy Missing ({esc(sp_a["label"])} &#x2192; {esc(sp_b["label"])})</button>""" if (sp_a and sp_b and sp_b.get("writable")) else ""
    csv_link = f"""<a class="ui-btn" href="{_P}/compare.csv?a={urllib.parse.quote(a_ref)}&amp;b={urllib.parse.quote(b_ref)}&amp;by={by}" download>&#x2B07; CSV</a>"""
    head = f"""<div class="row" style="flex-wrap:wrap;gap:.35rem;margin-bottom:.4rem"><button class="ui-btn" {post("view", view="scan", root=rb, sid=sb)}>&#x2190; Back</button><span class="form-title grow">{esc(lbl(ra, sa, sp_a))} &#x2192; {esc(lbl(rb, sb, sp_b))} ({by})</span>{sync_btn}{csv_link}</div>{weak}"""
    if by == "content":
        return f"""{head}<div class="info-bar">{len(c["only_a"])} only in A &#xB7; {len(c["only_b"])} only in B</div>
            <details class="sec" open><summary>Only in {esc(lbl(ra, sa, sp_a))} ({len(c["only_a"])})</summary>{_rows(c["only_a"], a)}</details>
            <details class="sec"><summary>Only in {esc(lbl(rb, sb, sp_b))} ({len(c["only_b"])})</summary>{_rows(c["only_b"], b)}</details>"""
    return f"""{head}<div class="info-bar">{c["same"]} unchanged &#xB7; {len(c["added"])} added &#xB7; {len(c["removed"])} removed &#xB7; {len(c["changed"])} changed &#xB7; {len(c["moved"])} moved</div>
        <details class="sec" open><summary>Added ({len(c["added"])})</summary>{_rows(c["added"], b)}</details><details class="sec" open><summary>Removed ({len(c["removed"])})</summary>{_rows(c["removed"], a)}</details>
        <details class="sec"><summary>Changed ({len(c["changed"])})</summary>{_rows(c["changed"], b)}</details><details class="sec"><summary>Moved ({len(c["moved"])})</summary>{_rows(c["moved"], a, lambda m: f"{m[0]}  ->  {m[1]}")}</details>"""

def dups_html(scan_key: str, sid: str, sp: dict = None) -> str:
    m = INV.manifest(scan_key, sid)
    groups = INV.duplicates(m)
    wasted = sum(m[g[0]][0] * (len(g) - 1) for g in groups)
    stage_form = f"""<form class="row" style="flex-wrap:wrap;gap:.35rem;margin:.4rem 0" {post("stage_dedupe", root=scan_key, sid=sid)} hx-include="this">
        <span class="status-label">Keep rule:</span>
        <select name="keep_rule" class="module-select" style="width:auto"><option value="shortest">Keep shortest path</option><option value="oldest">Keep oldest file</option><option value="newest">Keep newest file</option></select>
        <input name="prefer_prefix" class="module-select" style="width:13rem" placeholder="Prefer keeping inside folder...">
        <button type="submit" class="ui-btn">Stage Duplicate Cleanup (to Trash)</button>
    </form>""" if (groups and sp and sp.get("writable")) else ""
    rows = "".join(f"""<div class="list-row"><div class="status-label">{len(g)} copies &#xB7; {size_str(m[g[0]][0])} each</div>{"".join(f'<div class="mono">{esc(p)}</div>' for p in g[:12])}</div>""" for g in groups[:150])
    return f"""<div class="row" style="margin-bottom:.4rem"><button class="ui-btn" {post("view", view="scan", root=scan_key, sid=sid)}>&#x2190; Back</button><span class="form-title grow">Duplicates - {esc(sp["label"] if sp else scan_key)}</span></div>
        <div class="info-bar">{len(groups)} group(s) &#xB7; {size_str(wasted)} in extra copies &#xB7; {"same content (SHA-256)" if INV.exact(m) else "same name & size (Full scan makes it exact)"}</div>{stage_form}{rows or '<div class="list-empty">No duplicates.</div>'}"""

def imported_html() -> str:
    rows = "".join(f"""<div class="list-row row"><span class="grow mono">{esc(f.name[:-9])}</span><span class="status-label">{size_str(f.stat().st_size)} gz</span><button class="cm-qbtn" {post("view", view="scan", root="@imported", sid=f.name[:-9])}>Open</button></div>""" for f in sorted((INV.DATA / "imported").glob("*.jsonl.gz")))
    return f"""<div class="row" style="margin-bottom:.4rem"><span class="form-title">Imported manifests</span></div><div class="status-label">Compare manifests from other machines/portals against local drives and backup roots.</div>
        <form hx-post="{_P}/import" hx-encoding="multipart/form-data" hx-target="#fms-import-msg" class="row" style="margin:.4rem 0"><input name="name" class="module-select" placeholder="name, e.g. home-photos" required pattern="[A-Za-z0-9_-]+"><input type="file" name="file" accept=".gz" required><button class="ui-btn">Import</button><span id="fms-import-msg" class="status-label"></span></form>
        {rows or '<div class="list-empty">None yet.</div>'}"""

def settings_html(sm_html: str, msg: str = "") -> str:
    p = INV.DATA / "roots.txt"
    return f"""<div class="row" style="margin-bottom:.4rem"><span class="form-title">FMS Settings &amp; External Roots</span><span class="status-label">{msg}</span></div>
        <div style="margin-bottom:.8rem">{sm_html}</div>
        <form class="node-form" {post("roots_save")} hx-include="this">
            <label class="status-label">External / Backup Roots - one per line: <code>name | /path/on/server</code> (defaults read-only) or <code>name | /path | rw</code> (allows staged organize/backup).</label>
            <textarea name="roots" class="cm-input mono" rows="6" placeholder="photos | /data/photos | rw&#10;backup | /mnt/backup | rw&#10;manga | /data/manga | ro">{esc(p.read_text(encoding="utf-8") if p.exists() else "")}</textarea>
            <div class="row"><span class="grow"></span><button type="submit" class="ui-btn">Save Roots</button></div>
        </form>"""

CSS = """
.fms-link{cursor:pointer;color:var(--text);} .fms-link:hover{color:var(--accent);}
.fms-grid{display:grid;grid-template-columns:repeat(auto-fill,minmax(9.5rem,1fr));gap:.5rem;padding:.2rem 0;}
.fms-card{position:relative;display:flex;flex-direction:column;border:var(--border-thick) solid var(--border);border-radius:var(--radius);overflow:hidden;cursor:pointer;background:var(--bg_panel);}
.fms-card:hover{border-color:var(--accent);}
.fms-thumb{width:100%;aspect-ratio:1/1;display:flex;align-items:center;justify-content:center;background:var(--bg);overflow:hidden;font-size:2.4rem;}
.fms-thumb img{width:100%;height:100%;object-fit:cover;}
.fms-cname{font-size:.74rem;padding:.25rem .35rem .15rem;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;}
.fms-cb{position:relative;z-index:2;width:1rem;height:1rem;cursor:pointer;}
.fms-card .fms-cb{position:absolute;top:.35rem;left:.35rem;}
"""

SCRIPT = """
function fmsUpRels(inp, outId){
  var el = document.getElementById(outId);
  if (el && inp && inp.files) el.value = JSON.stringify(Array.from(inp.files).map(function(f){ return f.webkitRelativePath || f.name; }));
}
function fmsSelAll(on){
  document.querySelectorAll('#fms-batch-form .fms-cb').forEach(function(cb){ cb.checked = !!on; });
}
"""
