# modules/fms/fms.py
"""
FMS - File Management System: true file manager + content-indexed inventory over Portal Server's Personal Drive (_users/<user>/), Common Drive (_common/), Made Media (_media/), and admin-configured external/backup roots.
Combines:
- Full file browser (List + Photo Gallery views, thumbnails, EXIF/media/text preview & quick edit, uploads, folder uploads, ZIP download, rename, multi-select).
- Stakes-based staging plans (cross-drive Copy/Move, Photo Date Organizer, File Type Sorter, Duplicate Cleanup, Backup Sync) with SHA-256 verification and reversible soft-Trash.
- Resumable quick/full SHA-256 scanning, manifest export/import, path & content diffs, and exact duplicate detection (preserved on the "fms" service).
"""
import io, os, re, csv, gzip, json, shutil, asyncio, zipfile, urllib.parse, importlib.util
from pathlib import Path
from typing import List
from fastapi import APIRouter, Request, HTTPException, Form, File, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, Response, RedirectResponse

MODULE_META = {"label": "FMS", "icon": "&#x1F5C2;", "description": "File Management System: browse drives, organize photos & files, stage moves/backups, scan & deduplicate"}
router = APIRouter()
ENV = {}
UI = BI = IM = SM = INV = BR = None
MAX_UPLOAD_BYTES = int(os.getenv("UPLOAD_LIMIT", 4096 * 1024 * 1024))

def _beside(name: str):
    spec = importlib.util.spec_from_file_location(f"modules.fms_{name}", Path(__file__).parent / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod

def init_module(env: dict):
    global UI, BI, IM, SM, INV, BR
    ENV.update(env)
    UI = env["templates"].env.globals.get("UI")
    BI = env["tools"]["built_ins"]
    INV = _beside("fms_inventory")
    BR = _beside("fms_browser")
    INV.init_dirs()
    BR.init(INV)
    SM = BI.SettingsPanel("FMS", [BI.SettingsGroup("defaults", "Settings", [
        BI.SettingField("common_write_roles", "Common Drive Write Access (roles)", "text", "admin", hint="Comma-separated roles allowed to upload/organize/trash in Common Drive (_common/). Users always own their Personal Drive."),
        BI.SettingField("verify_copy_hash", "Verify SHA-256 after staged copies", "checkbox", True, hint="Confirms every staged backup/copy byte-for-byte after writing."),
    ], json_path=str(INV.DATA / "settings.json"))])
    IM = env["InterfaceManager"](nesting_level=1, db_path=f"""{env["data_dir"]}/im_registry.db""")
    IM.scripts.update({f"fms_{k}": [fn] for k, fn in {
        "view": _h_view, "scan": _h_scan, "stop": _h_stop, "poll": _h_poll,
        "roots_save": _h_roots_save, "forget": _h_forget, "settings_save": _h_settings_save,
        "mkdir": _h_mkdir, "newfile": _h_newfile, "rename": _h_rename, "save_text": _h_save_text,
        "trash_one": _h_trash_one, "batch_trash": _h_batch_trash, "batch_stage": _h_batch_stage,
        "trash_restore": _h_trash_restore, "trash_purge": _h_trash_purge,
        "plan_apply": _h_plan_apply, "plan_stop": _h_plan_stop, "plan_poll": _h_plan_poll, "plan_del": _h_plan_del,
        "rule_save": _h_rule_save, "rule_preview": _h_rule_preview, "rule_del": _h_rule_del,
        "stage_backup": _h_stage_backup, "stage_dedupe": _h_stage_dedupe,
    }.items()})
    env["register_service"]("fms", {
        "roots": INV.roots, "scans": INV.scans, "manifest": INV.manifest,
        "compare": INV.compare, "duplicates": INV.duplicates,
        "spaces_for": INV.spaces_for, "stage_plan": INV.stage_plan, "apply_plan": INV.apply_plan,
    })

# --- Auth & Space Helpers ---

def _auth(request: Request) -> tuple:
    u = getattr(request.state, "user", None)
    if not u: raise HTTPException(403, "Login required")
    is_admin = getattr(u, "role", "user") == "admin"
    roles = [r.strip() for r in (SM.get("common_write_roles") or "admin").split(",") if r.strip()] if SM else ["admin"]
    common_w = is_admin or (getattr(u, "role", "user") in roles)
    return u.username, is_admin, common_w

def _admin(request: Request):
    _, is_admin, _ = _auth(request)
    if not is_admin: raise HTTPException(403, "Admin access required")

def _spaces(request: Request) -> list:
    u, is_admin, cw = _auth(request)
    return INV.spaces_for(u, is_admin, cw)

def _space(request: Request, sp_id: str) -> dict:
    u, is_admin, cw = _auth(request)
    try: return INV.get_space(sp_id, u, is_admin, cw)
    except PermissionError as e: raise HTTPException(403, str(e))

# --- Sidebar & Main Layout ---

def _scan_badge(rk: str) -> str:
    if rk in INV._JOBS: return "scanning"
    s = next((x for x in INV.scans(rk) if x["state"] == "done"), None)
    return f"""{s.get("files", "?")} files""" if s else ""

def _side_html(request: Request, v: dict) -> str:
    u, is_admin, _ = _auth(request)
    sps = _spaces(request)
    drives = [s for s in sps if s["kind"] == "drive"]
    ext_roots = [s for s in sps if s["kind"] == "root"]
    cur_sp, view = v.get("space") or "", v.get("view") or "browse"
    d_rows = "".join(f"""<div class="side-list-item{" active" if view in ("browse", "preview") and cur_sp == s["id"] else ""}" {BR.post("view", view="browse", space=s["id"], path="", mode=v.get("mode") or "list")}><span class="side-list-item-title">{BR.esc(s["label"])}</span><span class="status-label">{BR.esc(s["mode"])}</span></div>""" for s in drives)
    r_rows = "".join(f"""<div class="side-list-item{" active" if cur_sp == s["id"] or v.get("root") == s["scan_key"] else ""}" {BR.post("view", view="browse", space=s["id"], path="", mode=v.get("mode") or "list")}><span class="side-list-item-title">{BR.esc(s["label"])}</span><span class="status-label">{BR.esc(_scan_badge(s["scan_key"]) or s["mode"])}</span></div>""" for s in ext_roots)
    n_staged = sum(1 for p in INV.list_plans(u) if p.get("state") in ("staged", "running", "stopped"))
    ext_sec = f"""<div class="list-panel-hd"><span class="list-panel-title">External / Backup Roots</span></div>{r_rows or '<div class="list-empty">Add under Settings.</div>'}""" if is_admin else ""
    admin_btns = f"""<div class="side-list-item{" active" if view == "imported" else ""}" {BR.post("view", view="imported")}><span class="side-list-item-title">Imported Manifests</span></div>
        <div class="side-list-item{" active" if view == "settings" else ""}" {BR.post("view", view="settings")}><span class="side-list-item-title">Settings &amp; Roots</span></div>""" if is_admin else ""
    return f"""<div class="list-panel-hd"><span class="list-panel-title">Drives</span></div>{d_rows}
        {ext_sec}
        <div class="list-panel-hd"><span class="list-panel-title">Manage</span></div>
        <div class="side-list-item{" active" if view == "plans" else ""}" {BR.post("view", view="plans")}><span class="side-list-item-title">Staged Plans</span><span class="status-label">{n_staged or ""}</span></div>
        <div class="side-list-item{" active" if view == "rules" else ""}" {BR.post("view", view="rules")}><span class="side-list-item-title">Organize &amp; Rules</span></div>
        <div class="side-list-item{" active" if view == "trash" else ""}" {BR.post("view", view="trash", space=cur_sp or "@mine")}><span class="side-list-item-title">Trash</span></div>
        {admin_btns}"""

def _sm_form_html() -> str:
    g = SM.get_group("defaults")
    return f"""<form {BR.post("settings_save")} hx-include="this" style="display:flex;flex-direction:column;gap:.5rem">{g.render(g.load())}<div class="row"><button type="submit" class="ui-btn">Save Settings</button></div></form>"""

def _main_html(request: Request, v: dict, note: str = "") -> str:
    u, is_admin, _ = _auth(request)
    sps = _spaces(request)
    view = v.get("view") or "browse"
    if view == "settings" and is_admin: return BR.settings_html(_sm_form_html(), note)
    if view == "imported" and is_admin: return BR.imported_html()
    if view == "plans": return BR.plans_html(u, v.get("pid", ""), note)
    if view == "rules": return BR.rules_html(u, sps, note)
    if view == "trash": return BR.trash_html(sps, v.get("space", "@mine"), note)
    if view == "root":
        sp = _space(request, v.get("root") or v.get("space") or "@mine")
        return BR.root_html(sp)
    if view == "scan":
        if v.get("root") != "@imported": _space(request, v["root"])
        return BR.scan_html(v["root"], v["sid"], sps, is_admin)
    if view == "compare":
        return BR.compare_html(v["a"], v["b"], v.get("by", "path"), sps)
    if view == "dups":
        sp = None if v.get("root") == "@imported" else _space(request, v["root"])
        return BR.dups_html(v["root"], v["sid"], sp)
    if view == "preview":
        sp = _space(request, v.get("space") or "@mine")
        return BR.preview_html(sp, v.get("path", ""), v.get("back_path", ""), v.get("mode", "list"), str(v.get("edit")) == "1", note)
    sp = _space(request, v.get("space") or "@mine")
    return BR.browse_html(sp, sps, v.get("path", ""), v.get("mode", "list"), v.get("q", ""), v.get("kind", "all"), v.get("sort", "name"), note)

async def _view(request: Request) -> dict:
    v = await ENV["get_state"](request, scope="user", namespace="fms", key="view") or {}
    if not v: v = {"view": "browse", "space": "@mine", "path": "", "mode": "list"}
    return v

async def _show(request: Request, imr, v: dict, note: str = "", main: str = None):
    await ENV["set_state"](request, v, scope="user", namespace="fms", key="view")
    body = main if main is not None else await asyncio.to_thread(_main_html, request, v, note)
    side = await asyncio.to_thread(_side_html, request, v)
    imr.oob(body, "fms-main")
    return imr.oob(side, "fms-side")

def _as_list(val) -> list:
    if not val: return []
    return list(val) if isinstance(val, (list, tuple)) else [str(val)]

# --- Intent Handlers ---

async def _h_view(request, payload, imr):
    _auth(request)
    keys = ("view", "space", "path", "back_path", "mode", "q", "kind", "sort", "edit", "root", "sid", "a", "b", "by", "pid")
    return await _show(request, imr, {k: payload[k] for k in keys if k in payload and payload[k] is not None})

async def _h_mkdir(request, payload, imr):
    sp = _space(request, payload["space"])
    if not sp.get("writable"): raise HTTPException(403, f"{sp['label']} is read-only")
    sub, name = str(payload.get("path") or "").strip("/"), str(payload.get("name") or "").strip().strip("/")
    if not name or "/" in name or name in (".", ".."): raise HTTPException(400, "Invalid folder name")
    target = INV.safe_path(sp, f"{sub}/{name}" if sub else name)
    target.mkdir(parents=True, exist_ok=True)
    INV.notify_core([target], "created")
    return await _show(request, imr, {"view": "browse", "space": sp["id"], "path": sub, "mode": payload.get("mode", "list")}, f"Created folder {BR.esc(name)}.")

async def _h_newfile(request, payload, imr):
    sp = _space(request, payload["space"])
    if not sp.get("writable"): raise HTTPException(403, f"{sp['label']} is read-only")
    sub, name = str(payload.get("path") or "").strip("/"), str(payload.get("name") or "").strip().strip("/")
    if not name or "/" in name or name in (".", ".."): raise HTTPException(400, "Invalid file name")
    rel = f"{sub}/{name}" if sub else name
    target = INV.free_path(INV.safe_path(sp, rel))
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("", encoding="utf-8")
    INV.notify_core([target], "created")
    new_rel = target.relative_to(sp["path"].resolve()).as_posix()
    return await _show(request, imr, {"view": "preview", "space": sp["id"], "path": new_rel, "back_path": sub, "mode": payload.get("mode", "list"), "edit": "1"})

async def _h_rename(request, payload, imr):
    u, _, _ = _auth(request)
    sp = _space(request, payload["space"])
    if not sp.get("writable"): raise HTTPException(403, f"{sp['label']} is read-only")
    p = INV.safe_path(sp, payload["item"])
    new_name = str(payload.get("new_name") or "").strip().strip("/")
    if not new_name or "/" in new_name or new_name in (".", ".."): raise HTTPException(400, "Invalid name")
    dst = INV.free_path(p.with_name(new_name))
    p.rename(dst)
    INV.notify_core([p], "deleted")
    INV.notify_core([dst], "created")
    new_rel = dst.relative_to(sp["path"].resolve()).as_posix()
    INV._journal(u, op="rename", space=sp["id"], src=payload["item"], dst=new_rel)
    return await _show(request, imr, {"view": "preview", "space": sp["id"], "path": new_rel, "back_path": payload.get("back_path", ""), "mode": payload.get("mode", "list")}, f"Renamed to {BR.esc(dst.name)}.")

async def _h_save_text(request, payload, imr):
    u, _, _ = _auth(request)
    sp = _space(request, payload["space"])
    if not sp.get("writable"): raise HTTPException(403, f"{sp['label']} is read-only")
    p = INV.safe_path(sp, payload["item"])
    p.write_text(str(payload.get("text") or "").replace("\r\n", "\n"), encoding="utf-8")
    INV.notify_core([p], "modified")
    INV._journal(u, op="edit", space=sp["id"], src=payload["item"])
    return await _show(request, imr, {"view": "preview", "space": sp["id"], "path": payload["item"], "back_path": payload.get("back_path", ""), "mode": payload.get("mode", "list")}, "Saved.")

async def _h_trash_one(request, payload, imr):
    u, _, _ = _auth(request)
    sp = _space(request, payload["space"])
    await asyncio.to_thread(INV.move_to_trash, sp, payload["item"], u)
    return await _show(request, imr, {"view": "browse", "space": sp["id"], "path": payload.get("path", ""), "mode": payload.get("mode", "list")}, f"Moved {BR.esc(Path(payload['item']).name)} to Trash.")

async def _h_batch_trash(request, payload, imr):
    u, _, _ = _auth(request)
    sp = _space(request, payload["space"])
    items = _as_list(payload.get("items"))
    for rel in items: await asyncio.to_thread(INV.move_to_trash, sp, rel, u)
    return await _show(request, imr, {"view": "browse", "space": sp["id"], "path": payload.get("path", ""), "mode": payload.get("mode", "list")}, f"Moved {len(items)} item(s) to Trash." if items else "No items selected.")

async def _h_batch_stage(request, payload, imr):
    u, _, _ = _auth(request)
    sp = _space(request, payload["space"])
    dst_sp = _space(request, payload.get("dst_space") or sp["id"])
    dst_dir = str(payload.get("dst_dir") or "").strip("/")
    act = "move" if payload.get("action") == "move" else "copy"
    items = _as_list(payload.get("items"))
    if not items: return await _show(request, imr, {"view": "browse", "space": sp["id"], "path": payload.get("path", ""), "mode": payload.get("mode", "list")}, "Select at least one file or folder first.")
    def _build_ops():
        out = []
        for rel in items:
            p = INV.safe_path(sp, rel)
            if not p.exists(): continue
            sz = p.stat().st_size if p.is_file() else sum(x.stat().st_size for x in p.rglob("*") if x.is_file())
            dst = f"{dst_dir}/{p.name}" if dst_dir else p.name
            out.append({"action": act, "src_space": sp["id"], "src": rel, "dst_space": dst_sp["id"], "dst": dst, "size": sz, "why": "selected in browser"})
        return out
    ops = await asyncio.to_thread(_build_ops)
    plan = INV.stage_plan(u, f"{act.title()} {len(ops)} item(s) -> {dst_sp['label']}/{dst_dir}", ops, verify_hash=bool(SM.get("verify_copy_hash")))
    return await _show(request, imr, {"view": "plans", "pid": plan["id"]}, "Staged for review. Click Apply Plan to execute.")

async def _h_trash_restore(request, payload, imr):
    u, _, _ = _auth(request)
    sp = _space(request, payload["space"])
    res = INV.restore_trash(sp, payload["tid"], u)
    return await _show(request, imr, {"view": "trash", "space": sp["id"]}, f"Restored to {BR.esc(res['restored'])}.")

async def _h_trash_purge(request, payload, imr):
    u, _, _ = _auth(request)
    sp = _space(request, payload["space"])
    n = INV.purge_trash(sp, u, payload.get("tid", ""))
    return await _show(request, imr, {"view": "trash", "space": sp["id"]}, f"Permanently deleted {n} item(s).")

async def _h_plan_apply(request, payload, imr):
    u, is_admin, cw = _auth(request)
    INV.apply_plan(u, payload["pid"], is_admin, cw)
    return await _show(request, imr, {"view": "plans", "pid": payload["pid"]})

async def _h_plan_stop(request, payload, imr):
    _auth(request)
    if payload.get("pid") in INV._PLAN_JOBS: INV._PLAN_JOBS[payload["pid"]]["stop"] = True
    return await _show(request, imr, {"view": "plans", "pid": payload["pid"]})

async def _h_plan_poll(request, payload, imr):
    _auth(request)
    return await _show(request, imr, {"view": "plans", "pid": payload["pid"]})

async def _h_plan_del(request, payload, imr):
    u, _, _ = _auth(request)
    INV.delete_plan(u, payload["pid"])
    return await _show(request, imr, {"view": "plans"}, "Plan discarded.")

async def _h_rule_save(request, payload, imr):
    u, is_admin, cw = _auth(request)
    rule = INV.save_rule(u, {k: str(payload.get(k) or "").strip() for k in ("name", "kind", "action", "src_space", "src_sub", "dst_space", "dst_sub")})
    plan = await asyncio.to_thread(INV.build_rule_plan, u, is_admin, cw, rule)
    return await _show(request, imr, {"view": "plans", "pid": plan["id"]}, f"Rule saved & previewed ({len(plan['ops'])} op(s)).")

async def _h_rule_preview(request, payload, imr):
    u, is_admin, cw = _auth(request)
    rule = next((r for r in INV.list_rules(u) if r.get("id") == payload["rid"]), None)
    if not rule: raise HTTPException(404, "Rule not found")
    plan = await asyncio.to_thread(INV.build_rule_plan, u, is_admin, cw, rule)
    return await _show(request, imr, {"view": "plans", "pid": plan["id"]})

async def _h_rule_del(request, payload, imr):
    u, _, _ = _auth(request)
    INV.delete_rule(u, payload["rid"])
    return await _show(request, imr, {"view": "rules"}, "Rule deleted.")

async def _h_stage_backup(request, payload, imr):
    u, is_admin, cw = _auth(request)
    plan = await asyncio.to_thread(INV.build_backup_plan, u, is_admin, cw, payload["a"], payload["b"], payload.get("by", "content"))
    return await _show(request, imr, {"view": "plans", "pid": plan["id"]}, "Backup sync plan staged.")

async def _h_stage_dedupe(request, payload, imr):
    u, is_admin, cw = _auth(request)
    plan = await asyncio.to_thread(INV.build_dedupe_plan, u, is_admin, cw, payload["root"], payload["sid"], payload.get("keep_rule", "shortest"), payload.get("prefer_prefix", ""))
    return await _show(request, imr, {"view": "plans", "pid": plan["id"]}, "Duplicate cleanup staged (moves extras to reversible Trash).")

async def _h_scan(request, payload, imr):
    sp = _space(request, payload.get("space") or payload["root"])
    try: INV.start_scan(sp["scan_key"], str(payload.get("full")) == "1", payload.get("sid", ""), folder=sp["path"], space_id=sp["id"])
    except RuntimeError as e: return imr.oob(f"""<div class="err-box">{BR.esc(e)}</div>""", "fms-progress")
    return await _show(request, imr, {"view": "root", "root": sp["scan_key"], "space": sp["id"]})

async def _h_stop(request, payload, imr):
    _space(request, payload.get("root", ""))
    if payload.get("root") in INV._JOBS: INV._JOBS[payload["root"]]["stop"] = True
    return imr.oob(f"""<div class="status-label">Stopping after the current file...</div><div {BR.post("poll", root=payload.get("root", ""))} hx-trigger="load delay:2s"></div>""", "fms-progress")

async def _h_poll(request, payload, imr):
    sp = _space(request, payload.get("root", ""))
    if sp["scan_key"] in INV._JOBS: return imr.oob(BR.progress_html(sp["scan_key"]), "fms-progress")
    return await _show(request, imr, {"view": "root", "root": sp["scan_key"], "space": sp["id"]})

async def _h_roots_save(request, payload, imr):
    _admin(request)
    (INV.DATA / "roots.txt").write_text(payload.get("roots", ""), encoding="utf-8")
    return await _show(request, imr, {"view": "settings"}, f"Saved - {len(INV.root_entries())} external root(s).")

async def _h_settings_save(request, payload, imr):
    _admin(request)
    SM.get_group("defaults").save({k: payload[k] for k in ("common_write_roles", "verify_copy_hash") if k in payload})
    return await _show(request, imr, {"view": "settings"}, "Settings saved.")

async def _h_forget(request, payload, imr):
    sp = _space(request, payload["root"])
    for ext in (".json", ".jsonl.gz", ".part"): (INV._sdir(sp["scan_key"]) / f"""{Path(payload["sid"]).name}{ext}""").unlink(missing_ok=True)
    return await _show(request, imr, {"view": "root", "root": sp["scan_key"], "space": sp["id"]})

# --- Routes ---

@router.get("/")
async def index(request: Request):
    if not getattr(request.state, "user", None): return RedirectResponse(url="/login")
    v = await _view(request)
    side_h, main_h = await asyncio.to_thread(_side_html, request, v), await asyncio.to_thread(_main_html, request, v)
    side = UI.toolbar(side="left", content=f"""<div id="fms-side" class="scroll-pane">{side_h}</div>""", size="16rem", overlay=False, start_open=True, resizable=True, id="fms-left", nesting_level=1)
    return ENV["templates"].TemplateResponse(name="base.html", request=request, context={"request": request, "user": request.state.user, "nesting_level": 1, "shell_id": IM.branch_id, "toolbars": {"left": side}, "content": f"""<div id="fms-main" class="scroll-pane">{main_h}</div>""", "extra_css": BR.CSS, "extra_script": BR.SCRIPT})

@router.get("/raw/{space_id}/{path:path}")
async def serve_raw(request: Request, space_id: str, path: str):
    sp = _space(request, space_id)
    p = INV.safe_path(sp, path)
    if not p.is_file(): raise HTTPException(404)
    return FileResponse(p)

@router.get("/thumb/{space_id}/{path:path}")
async def serve_thumb(request: Request, space_id: str, path: str):
    sp = _space(request, space_id)
    p = INV.safe_path(sp, path)
    if not p.is_file(): raise HTTPException(404)
    try: return FileResponse(await asyncio.to_thread(BR.ensure_thumb, p), media_type="image/jpeg")
    except Exception: return FileResponse(p)

@router.get("/download/{space_id}/{path:path}")
async def download_file(request: Request, space_id: str, path: str):
    sp = _space(request, space_id)
    p = INV.safe_path(sp, path)
    if not p.is_file(): raise HTTPException(404)
    return FileResponse(p, filename=p.name)

@router.post("/download_zip")
async def download_zip(request: Request):
    form = await request.form()
    sp = _space(request, str(form.get("space") or "@mine"))
    items = [str(x) for x in form.getlist("items") if str(x).strip()]
    if not items: raise HTTPException(400, "No items selected")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for rel in items:
            p = INV.safe_path(sp, rel)
            if p.is_file(): zf.write(p, rel)
            elif p.is_dir():
                for f in sorted(p.rglob("*")):
                    if f.is_file() and INV.TRASH_DIR not in f.parts: zf.write(f, f.relative_to(sp["path"].resolve()).as_posix())
    return Response(buf.getvalue(), media_type="application/zip", headers={"Content-Disposition": f'attachment; filename="fms-{re.sub(r"[^A-Za-z0-9_-]", "_", sp["scan_key"])}.zip"'})

@router.post("/upload", response_class=HTMLResponse)
async def upload_files(request: Request, space: str = Form(...), path: str = Form(""), mode: str = Form("list"), rel_paths: str = Form("[]"), files: List[UploadFile] = File(...)):
    u, _, _ = _auth(request)
    sp = _space(request, space)
    if not sp.get("writable"): raise HTTPException(403, f"{sp['label']} is read-only")
    sub = path.strip("/")
    try: rels = json.loads(rel_paths or "[]")
    except Exception: rels = []
    n = 0
    for i, f in enumerate(files):
        if not f.filename: continue
        raw_rel = str(rels[i] if i < len(rels) and rels[i] else f.filename).replace("\\", "/").lstrip("/")
        full_rel = f"{sub}/{raw_rel}" if sub else raw_rel
        dest = INV.free_path(INV.safe_path(sp, full_rel))
        dest.parent.mkdir(parents=True, exist_ok=True)
        sz = 0
        with dest.open("wb") as out:
            while chunk := await f.read(65536):
                sz += len(chunk)
                if sz > MAX_UPLOAD_BYTES: dest.unlink(missing_ok=True); raise HTTPException(413, f"{raw_rel} exceeds upload limit")
                out.write(chunk)
        INV.notify_core([dest], "created")
        n += 1
    INV._journal(u, op="upload", space=sp["id"], dir=sub, count=n)
    v = {"view": "browse", "space": sp["id"], "path": sub, "mode": mode}
    await ENV["set_state"](request, v, scope="user", namespace="fms", key="view")
    return HTMLResponse(BR.browse_html(sp, _spaces(request), sub, mode, note=f"Uploaded {n} file(s)."))

@router.get("/export/{root}/{sid}")
async def export(request: Request, root: str, sid: str):
    if root == "@imported": _admin(request)
    else: _space(request, root)
    p = INV.DATA / "imported" / f"{Path(sid).name}.jsonl.gz" if root == "@imported" else INV._sdir(root) / f"{Path(sid).name}.jsonl.gz"
    if not p.exists(): raise HTTPException(404)
    return FileResponse(p, filename=f"""fms-{re.sub(r"[^A-Za-z0-9_-]", "_", root)}-{Path(sid).name}.jsonl.gz""", media_type="application/gzip")

@router.get("/compare.csv")
async def compare_csv(request: Request, a: str, b: str, by: str = "path"):
    (ra, sa), (rb, sb) = tuple(a.split("|", 1)), tuple(b.split("|", 1))
    for rk in (ra, rb):
        if rk == "@imported": _admin(request)
        else: _space(request, rk)
    ma, mb = INV.manifest(ra, sa), INV.manifest(rb, sb)
    c, out = INV.compare(ma, mb, by), io.StringIO()
    w = csv.writer(out)
    w.writerow(["change", "path", "to", "size"])
    for k in ("added", "removed", "changed", "only_a", "only_b"):
        for p in c.get(k, []): w.writerow([k, p, "", (mb if k in ("added", "changed", "only_b") else ma)[p][0]])
    for x, y in c.get("moved", []): w.writerow(["moved", x, y, ma[x][0]])
    return Response(out.getvalue(), media_type="text/csv", headers={"Content-Disposition": f'attachment; filename="fms-compare-{by}.csv"'})

@router.post("/import")
async def import_manifest(request: Request):
    _admin(request)
    form = await request.form()
    name, data = re.sub(r"[^A-Za-z0-9_-]", "_", form.get("name", "")) or "imported", await form["file"].read()
    try: rows = [json.loads(l) for l in gzip.decompress(data).decode("utf-8").splitlines() if l.strip()]
    except (OSError, ValueError) as e: return HTMLResponse(f"""<span style="color:#ff5f5f">Not an FMS manifest ({BR.esc(e)})</span>""")
    if not all(isinstance(r, list) and len(r) == 4 and isinstance(r[0], str) and isinstance(r[1], int) for r in rows): return HTMLResponse("""<span style="color:#ff5f5f">Not an FMS manifest (each line must be [path, size, mtime, sha256])</span>""")
    dest, n = INV.DATA / "imported" / f"{name}.jsonl.gz", 2
    while dest.exists(): dest, n = INV.DATA / "imported" / f"{name}-{n}.jsonl.gz", n + 1
    dest.write_bytes(data)
    return HTMLResponse(f"""&#x2713; {len(rows)} files as {BR.esc(dest.name[:-9])}<div id="fms-main" hx-swap-oob="innerHTML">{BR.imported_html()}</div>""")
