# modules/fms/fms_inventory.py
"""FMS inventory, spaces/roots registry, declarative rules, stakes-based staging plans, and reversible soft-trash."""
import os, re, gzip, json, stat, time, uuid, shutil, asyncio, hashlib, posixpath
from datetime import datetime
from pathlib import Path

DATA = Path("./data/fms")
PORTAL_DATA = Path("./data")
TRASH_DIR = ".fms_trash"
_JOBS = {}        # scan_key -> live scan counters
_PLAN_JOBS = {}   # plan_id -> live plan apply counters
_TASKS = set()

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".tif", ".tiff", ".heic", ".svg"}
VIDEO_EXTS = {".mp4", ".webm", ".mov", ".mkv", ".avi", ".m4v", ".ogv"}
AUDIO_EXTS = {".mp3", ".wav", ".ogg", ".flac", ".m4a", ".opus", ".aac"}
DOC_EXTS = {".md", ".txt", ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".csv", ".ppt", ".pptx", ".odt", ".rtf", ".epub", ".cbz", ".cbr"}
ARCH_EXTS = {".zip", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".7z", ".rar"}
CODE_EXTS = {".py", ".js", ".ts", ".html", ".css", ".json", ".jsonl", ".yaml", ".yml", ".toml", ".sh", ".ps1", ".sql", ".c", ".cpp", ".h", ".rs", ".go"}

TYPE_MAP = (
    ("Images", IMAGE_EXTS), ("Video", VIDEO_EXTS), ("Audio", AUDIO_EXTS),
    ("Documents", DOC_EXTS), ("Archives", ARCH_EXTS), ("Code", CODE_EXTS),
)
_DATE_RE = re.compile(r"(?:^|[^\d])((?:19|20)\d{2})[-_.]?(0[1-9]|1[0-2])[-_.]?(0[1-9]|[12]\d|3[01])(?:[^\d]|$)")

def init_dirs():
    for d in ("scans", "imported", "plans", "rules", "thumbs"):
        (DATA / d).mkdir(parents=True, exist_ok=True)
    for f in (DATA / "scans").glob("*/*.json"):
        try:
            s = json.loads(f.read_text(encoding="utf-8"))
            if s.get("state") == "running": f.write_text(json.dumps({**s, "state": "stopped"}), encoding="utf-8")
        except Exception: pass

def clean_user(u: str) -> str:
    s = re.sub(r"[^A-Za-z0-9._-]", "", str(u or ""))
    return "" if s in ("", ".", "..") else s

# --- Roots & Spaces ---

def root_entries() -> list:
    """Admin-defined external/backup roots from data/fms/roots.txt: 'name | folder [| ro|rw]' (default ro for safety)."""
    p = DATA / "roots.txt"
    if not p.exists(): return []
    out = []
    for line in p.read_text(encoding="utf-8").splitlines():
        s = line.strip()
        if not s or s.startswith("#"): continue
        parts = [x.strip() for x in s.split("|")]
        if len(parts) >= 2 and parts[0] and parts[1]:
            mode = parts[2].lower() if len(parts) >= 3 and parts[2].lower() in ("ro", "rw") else "ro"
            out.append({"id": parts[0], "label": parts[0], "path": Path(parts[1]).expanduser(), "writable": mode == "rw", "kind": "root", "mode": mode})
    return out

def roots() -> dict:
    """Compatibility helper: name -> Path for admin-configured external roots."""
    return {r["id"]: r["path"] for r in root_entries()}

def spaces_for(username: str, is_admin: bool, common_write: bool = False) -> list:
    """All drives & roots accessible to this user: Personal Drive (@mine), Common Drive (@common), Made Media (@media), plus Admin Roots."""
    u = clean_user(username)
    out = []
    if u:
        up = (PORTAL_DATA / "_users" / u).resolve()
        up.mkdir(parents=True, exist_ok=True)
        out.append({"id": "@mine", "scan_key": f"user_{u}", "label": "My Drive", "sub": f"_users/{u}", "path": up, "writable": True, "kind": "drive", "mode": "rw"})
    cp = (PORTAL_DATA / "_common").resolve(); cp.mkdir(parents=True, exist_ok=True)
    out.append({"id": "@common", "scan_key": "common", "label": "Common Drive", "sub": "_common", "path": cp, "writable": bool(is_admin or common_write), "kind": "drive", "mode": "rw" if (is_admin or common_write) else "ro"})
    if is_admin:
        for r in root_entries():
            out.append({**r, "scan_key": r["id"], "sub": str(r["path"])})
    return out

def get_space(space_id: str, username: str, is_admin: bool, common_write: bool = False) -> dict:
    sp = next((s for s in spaces_for(username, is_admin, common_write) if s["id"] == space_id or s["scan_key"] == space_id), None)
    if not sp: raise PermissionError(f"drive or root {space_id!r} is not accessible")
    return sp

def safe_path(sp: dict, rel: str = "") -> Path:
    base = sp["path"].resolve()
    clean = str(rel or "").replace("\\", "/").lstrip("/")
    if not clean or clean == ".": return base
    if ".." in Path(clean).parts: raise ValueError(f"invalid path: {rel}")
    p = (base / clean).resolve()
    if p != base and base not in p.parents: raise ValueError(f"path escapes {sp['id']}: {rel}")
    return p

def free_path(dest: Path) -> Path:
    """Stakes Rule: never overwrite silently; pick free name (-2, -3, ...)."""
    if not dest.exists(): return dest
    stem, suf = (dest.stem, dest.suffix) if not dest.is_dir() else (dest.name, "")
    for i in range(2, 10000):
        cand = dest.with_name(f"{stem}-{i}{suf}")
        if not cand.exists(): return cand
    return dest.with_name(f"{stem}-{uuid.uuid4().hex[:6]}{suf}")

def notify_core(paths: list, event_type: str = "modified"):
    """Syncs FMS filesystem mutations directly into Portal Core's file_server.py registry so Wiki & core trees update immediately."""
    try:
        from core_files.file_server import notify_manual_mutation
        notify_manual_mutation([str(Path(p).resolve().as_posix()) for p in paths], event_type)
    except Exception:
        pass

def _journal(who: str, **rec):
    DATA.mkdir(parents=True, exist_ok=True)
    with open(DATA / "journal.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps({"t": datetime.now().isoformat(timespec="seconds"), "by": who, **rec}, ensure_ascii=False) + "\n")

# --- Scans & Manifests (existing FMS API preserved + extended to built-in drives) ---

def _sdir(scan_key: str) -> Path: return DATA / "scans" / re.sub(r"[^A-Za-z0-9_-]", "_", scan_key)
def _meta_path(scan_key: str, sid: str) -> Path: return _sdir(scan_key) / f"{sid}.json"
def _write_meta(s: dict): _meta_path(s["root"], s["sid"]).write_text(json.dumps(s), encoding="utf-8")

def scans(scan_key: str) -> list:
    d = _sdir(scan_key)
    return sorted((json.loads(f.read_text(encoding="utf-8")) for f in d.glob("*.json")), key=lambda s: s["started"], reverse=True) if d.exists() else []

def scan_meta(scan_key: str, sid: str) -> dict:
    return json.loads(_meta_path(scan_key, sid).read_text(encoding="utf-8")) if scan_key != "@imported" else {"root": "@imported", "sid": sid, "state": "done", "full": True, "started": "", "path": "imported"}

def manifest(scan_key: str, sid: str) -> dict:
    p = DATA / "imported" / f"{sid}.jsonl.gz" if scan_key == "@imported" else _sdir(scan_key) / f"{sid}.jsonl.gz"
    with gzip.open(p, "rt", encoding="utf-8") as f: return {r[0]: r[1:] for r in map(json.loads, f)}

def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""): h.update(chunk)
    return h.hexdigest()

def _scan(s: dict, job: dict):
    folder, d = Path(s["path"]), _sdir(s["root"])
    part_p = d / f"""{s["sid"]}.part"""
    last = next((x for x in scans(s["root"]) if x["state"] == "done" and x["sid"] != s["sid"]), None)
    known = manifest(s["root"], last["sid"]) if last else {}
    done = {r[0]: r[1:] for r in map(json.loads, part_p.read_text(encoding="utf-8").splitlines())} if part_p.exists() else {}
    job.update(files=len(done), bytes=sum(v[0] for v in done.values()))
    with part_p.open("a", encoding="utf-8") as part:
        for dirpath, dirs, files in os.walk(folder, onerror=lambda e: job["errors"].append(f"{e.filename}: {e.strerror}")):
            dirs[:] = sorted(x for x in dirs if x != TRASH_DIR)
            for name in sorted(files):
                if job["stop"]: break
                p = Path(dirpath) / name
                rel = p.relative_to(folder).as_posix()
                try: st = p.lstat()
                except OSError as e: job["errors"].append(f"{rel}: {e}"); continue
                if not stat.S_ISREG(st.st_mode) or (rel in done and done[rel][:2] == [st.st_size, st.st_mtime_ns]): continue
                k = known.get(rel)
                h = k[2] if k and k[:2] == [st.st_size, st.st_mtime_ns] else ""
                job["reused"] += bool(h)
                if s["full"] and not h:
                    try: h = sha256_file(p)
                    except OSError as e: job["errors"].append(f"{rel}: {e}"); continue
                    job["hashed"] += 1
                part.write(json.dumps([rel, st.st_size, st.st_mtime_ns, h]) + "\n")
                job["files"] += 1
                job["bytes"] += st.st_size
            if job["stop"]: break
    if job["stop"]: return
    rows = {r[0]: r for r in map(json.loads, part_p.read_text(encoding="utf-8").splitlines())}
    with gzip.open(d / f"""{s["sid"]}.jsonl.gz""", "wt", encoding="utf-8") as out:
        for rel in sorted(rows): out.write(json.dumps(rows[rel]) + "\n")
    part_p.unlink()

async def _run_scan(s: dict, job: dict):
    try:
        await asyncio.to_thread(_scan, s, job)
        s.update(state="stopped" if job["stop"] else "done", finished=datetime.now().isoformat(timespec="seconds"))
    except Exception as e:
        s.update(state="stopped", error=f"{type(e).__name__}: {e}"[:300])
    s.update(files=job["files"], bytes=job["bytes"], hashed=job["hashed"], reused=job["reused"], errors=job["errors"][:20], error_count=len(job["errors"]))
    _write_meta(s)
    _JOBS.pop(s["root"], None)

def start_scan(scan_key: str, full: bool, sid: str = "", folder: Path = None, space_id: str = "") -> dict:
    if scan_key in _JOBS: raise RuntimeError(f"{scan_key} is being scanned already")
    target = Path(folder) if folder is not None else roots()[scan_key]
    if not target.is_dir(): raise RuntimeError(f"{target} is not a folder on this server")
    s = {**scan_meta(scan_key, sid), "state": "running"} if sid else {"root": scan_key, "space_id": space_id or scan_key, "sid": datetime.now().strftime("%Y%m%d-%H%M%S"), "path": str(target), "full": full, "started": datetime.now().isoformat(timespec="seconds"), "state": "running"}
    _sdir(scan_key).mkdir(parents=True, exist_ok=True)
    _write_meta(s)
    _JOBS[scan_key] = {"files": 0, "bytes": 0, "hashed": 0, "reused": 0, "errors": [], "stop": False, "sid": s["sid"]}
    t = asyncio.create_task(_run_scan(s, _JOBS[scan_key]))
    _TASKS.add(t)
    t.add_done_callback(_TASKS.discard)
    return s

def exact(*ms) -> bool: return all(m and all(v[2] for v in m.values()) for m in ms)
def _keyer(*ms): return (lambda m, p: m[p][2]) if exact(*ms) else (lambda m, p: f"{m[p][0]}|{posixpath.basename(p)}")

def compare(a: dict, b: dict, by: str = "path") -> dict:
    key = _keyer(a, b)
    if by == "content":
        ka, kb = {key(a, p) for p in a}, {key(b, p) for p in b}
        return {"by": "content", "only_a": sorted(p for p in a if key(a, p) not in kb), "only_b": sorted(p for p in b if key(b, p) not in ka)}
    removed, added = sorted(set(a) - set(b)), sorted(set(b) - set(a))
    changed = sorted(p for p in set(a) & set(b) if a[p][0] != b[p][0] or (a[p][2] and b[p][2] and a[p][2] != b[p][2]))
    arrivals = {}
    for p in added: arrivals.setdefault(key(b, p), []).append(p)
    moved = [(p, arrivals[key(a, p)].pop(0)) for p in removed if arrivals.get(key(a, p))]
    gone, came = {x for x, _ in moved}, {y for _, y in moved}
    return {"by": "path", "added": [p for p in added if p not in came], "removed": [p for p in removed if p not in gone], "changed": changed, "moved": moved, "same": len(set(a) & set(b)) - len(changed)}

def duplicates(m: dict) -> list:
    key, g = _keyer(m), {}
    for p in m:
        if m[p][0]: g.setdefault(key(m, p), []).append(p)
    return sorted((v for v in g.values() if len(v) > 1), key=lambda v: -m[v[0]][0] * (len(v) - 1))

# --- Soft Trash (.fms_trash/ inside each writable space/root) ---

def _trash_index(sp: dict) -> Path: return sp["path"].resolve() / TRASH_DIR / "index.jsonl"

def move_to_trash(sp: dict, rel: str, who: str) -> dict:
    if not sp.get("writable"): raise PermissionError(f"{sp['label']} is read-only")
    p = safe_path(sp, rel)
    if not p.exists() or p == sp["path"].resolve(): raise FileNotFoundError(rel)
    tid = f"{datetime.now().strftime('%Y%m%d-%H%M%S')}_{uuid.uuid4().hex[:6]}"
    troot = sp["path"].resolve() / TRASH_DIR
    dest = troot / tid / p.name
    dest.parent.mkdir(parents=True, exist_ok=True)
    sz = p.stat().st_size if p.is_file() else sum(x.stat().st_size for x in p.rglob("*") if x.is_file())
    is_dir = p.is_dir()
    shutil.move(str(p), str(dest))
    notify_core([p], "deleted")
    rec = {"id": tid, "orig": rel.lstrip("/"), "stored": f"{tid}/{p.name}", "size": sz, "is_dir": is_dir, "by": who, "at": datetime.now().isoformat(timespec="seconds"), "state": "trashed"}
    with open(_trash_index(sp), "a", encoding="utf-8") as f: f.write(json.dumps(rec, ensure_ascii=False) + "\n")
    _journal(who, op="trash", space=sp["id"], src=rel, trash_id=tid)
    return rec

def list_trash(sp: dict) -> list:
    idx = _trash_index(sp)
    if not idx.exists(): return []
    rows = {}
    for line in idx.read_text(encoding="utf-8").splitlines():
        if line.strip():
            r = json.loads(line)
            rows[r["id"]] = r
    troot = sp["path"].resolve() / TRASH_DIR
    return sorted((r for r in rows.values() if r.get("state") == "trashed" and (troot / r["stored"]).exists()), key=lambda r: r.get("at", ""), reverse=True)

def restore_trash(sp: dict, tid: str, who: str) -> dict:
    if not sp.get("writable"): raise PermissionError(f"{sp['label']} is read-only")
    rec = next((r for r in list_trash(sp) if r["id"] == tid), None)
    if not rec: raise FileNotFoundError(f"trash item {tid} not found")
    src = sp["path"].resolve() / TRASH_DIR / rec["stored"]
    dst = free_path(safe_path(sp, rec["orig"]))
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src), str(dst))
    notify_core([dst], "created")
    try: src.parent.rmdir()
    except OSError: pass
    restored_rel = dst.relative_to(sp["path"].resolve()).as_posix()
    with open(_trash_index(sp), "a", encoding="utf-8") as f:
        f.write(json.dumps({**rec, "state": "restored", "restored_to": restored_rel, "at_restore": datetime.now().isoformat(timespec="seconds")}, ensure_ascii=False) + "\n")
    _journal(who, op="restore_trash", space=sp["id"], trash_id=tid, dst=restored_rel)
    return {"restored": restored_rel}

def purge_trash(sp: dict, who: str, tid: str = "") -> int:
    if not sp.get("writable"): raise PermissionError(f"{sp['label']} is read-only")
    items = [r for r in list_trash(sp) if not tid or r["id"] == tid]
    troot = sp["path"].resolve() / TRASH_DIR
    n = 0
    for rec in items:
        p = troot / rec["stored"]
        if p.exists(): shutil.rmtree(p) if p.is_dir() else p.unlink()
        try: p.parent.rmdir()
        except OSError: pass
        with open(_trash_index(sp), "a", encoding="utf-8") as f:
            f.write(json.dumps({**rec, "state": "purged", "at_purge": datetime.now().isoformat(timespec="seconds")}, ensure_ascii=False) + "\n")
        n += 1
    _journal(who, op="purge_trash", space=sp["id"], count=n, trash_id=tid or "*")
    return n

# --- Stakes-Based Staged Plans (preview -> approve -> verified apply) ---

def _plans_dir(username: str) -> Path:
    d = DATA / "plans" / (clean_user(username) or "admin")
    d.mkdir(parents=True, exist_ok=True)
    return d

def list_plans(username: str) -> list:
    return sorted((json.loads(f.read_text(encoding="utf-8")) for f in _plans_dir(username).glob("*.json")), key=lambda p: p.get("created", ""), reverse=True)

def load_plan(username: str, pid: str) -> dict:
    p = _plans_dir(username) / f"{Path(pid).name}.json"
    if not p.exists(): raise FileNotFoundError(f"plan {pid} not found")
    return json.loads(p.read_text(encoding="utf-8"))

def save_plan(username: str, plan: dict) -> dict:
    p = _plans_dir(username) / f"{plan['id']}.json"
    p.write_text(json.dumps(plan, indent=1, ensure_ascii=False), encoding="utf-8")
    return plan

def delete_plan(username: str, pid: str):
    (_plans_dir(username) / f"{Path(pid).name}.json").unlink(missing_ok=True)

def stage_plan(username: str, title: str, ops: list, about: str = "", verify_hash: bool = True) -> dict:
    """Creates a previewable staged plan. Each op: {'action': 'move'|'copy'|'trash', 'src_space', 'src', 'dst_space'?, 'dst'?, 'size', 'why'?}."""
    pid = f"plan-{datetime.now().strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:5]}"
    plan = {
        "id": pid, "owner": username, "title": title, "about": about, "state": "staged",
        "verify_hash": bool(verify_hash), "created": datetime.now().isoformat(timespec="seconds"),
        "ops": ops, "total_bytes": sum(int(o.get("size") or 0) for o in ops),
        "done": 0, "failed": 0, "errors": [],
    }
    return save_plan(username, plan)

def _apply_ops_sync(plan: dict, username: str, is_admin: bool, common_write: bool, job: dict):
    verify = bool(plan.get("verify_hash", True))
    for op in plan.get("ops") or []:
        if job["stop"]: break
        act = op["action"]
        try:
            src_sp = get_space(op["src_space"], username, is_admin, common_write)
            src_p = safe_path(src_sp, op["src"])
            if not src_p.exists(): raise FileNotFoundError(f"missing source: {op['src']}")
            if act == "trash":
                move_to_trash(src_sp, op["src"], username)
            elif act in ("move", "copy"):
                dst_sp = get_space(op.get("dst_space") or op["src_space"], username, is_admin, common_write)
                if not dst_sp.get("writable"): raise PermissionError(f"{dst_sp['label']} is read-only")
                if act == "move" and not src_sp.get("writable"): raise PermissionError(f"{src_sp['label']} is read-only")
                dst_p = free_path(safe_path(dst_sp, op["dst"]))
                dst_p.parent.mkdir(parents=True, exist_ok=True)
                if act == "copy":
                    if src_p.is_dir(): shutil.copytree(src_p, dst_p)
                    else:
                        shutil.copy2(src_p, dst_p)
                        if verify and sha256_file(src_p) != sha256_file(dst_p):
                            dst_p.unlink(missing_ok=True)
                            raise IOError("SHA-256 verification failed after copy")
                    notify_core([dst_p], "created")
                else:
                    shutil.move(str(src_p), str(dst_p))
                    notify_core([src_p], "deleted")
                    notify_core([dst_p], "created")
                _journal(username, op=act, src_space=src_sp["id"], src=op["src"], dst_space=dst_sp["id"], dst=dst_p.relative_to(dst_sp["path"].resolve()).as_posix(), plan=plan["id"])
            else:
                raise ValueError(f"unknown action {act!r}")
            job["done"] += 1
        except Exception as e:
            job["failed"] += 1
            job["errors"].append(f"{op.get('src')}: {type(e).__name__}: {e}")

async def _run_plan(plan: dict, username: str, is_admin: bool, common_write: bool, job: dict):
    try:
        await asyncio.to_thread(_apply_ops_sync, plan, username, is_admin, common_write, job)
        plan["state"] = "stopped" if job["stop"] else ("done_with_errors" if job["failed"] else "done")
    except Exception as e:
        plan["state"] = "failed"
        job["errors"].append(f"{type(e).__name__}: {e}")
    plan.update(done=job["done"], failed=job["failed"], errors=job["errors"][:30], finished=datetime.now().isoformat(timespec="seconds"))
    save_plan(username, plan)
    _PLAN_JOBS.pop(plan["id"], None)

def apply_plan(username: str, pid: str, is_admin: bool, common_write: bool = False) -> dict:
    plan = load_plan(username, pid)
    if pid in _PLAN_JOBS: raise RuntimeError("plan is already running")
    if plan["state"] not in ("staged", "stopped"): raise RuntimeError(f"plan state is {plan['state']}")
    plan["state"] = "running"
    save_plan(username, plan)
    job = {"done": 0, "failed": 0, "total": len(plan.get("ops") or []), "errors": [], "stop": False}
    _PLAN_JOBS[pid] = job
    t = asyncio.create_task(_run_plan(plan, username, is_admin, common_write, job))
    _TASKS.add(t)
    t.add_done_callback(_TASKS.discard)
    return plan

# --- Rules as Data (Photo Date Organizer, Type Sorter, Backup Sync, Dedupe Cleanup) ---

def _rules_path(username: str) -> Path: return DATA / "rules" / f"{clean_user(username) or 'admin'}.json"

def list_rules(username: str) -> list:
    p = _rules_path(username)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else []

def save_rule(username: str, rule: dict) -> dict:
    rs = list_rules(username)
    rid = rule.get("id") or f"rule-{uuid.uuid4().hex[:6]}"
    rec = {**rule, "id": rid, "updated": datetime.now().isoformat(timespec="seconds")}
    rs = [r for r in rs if r.get("id") != rid] + [rec]
    _rules_path(username).write_text(json.dumps(rs, indent=1, ensure_ascii=False), encoding="utf-8")
    return rec

def delete_rule(username: str, rid: str):
    rs = [r for r in list_rules(username) if r.get("id") != rid]
    _rules_path(username).write_text(json.dumps(rs, indent=1, ensure_ascii=False), encoding="utf-8")

def _exif_date(p: Path) -> str:
    """Extracts YYYY/MM from EXIF DateTimeOriginal/DateTime, filename date pattern, or file mtime."""
    if p.suffix.lower() in (".jpg", ".jpeg", ".tif", ".tiff", ".webp"):
        try:
            from PIL import Image
            with Image.open(p) as im:
                ex = im.getexif()
                raw = ex.get(36867) or ex.get(306) or ""
                if isinstance(raw, str) and len(raw) >= 7 and raw[4] in (":", "-"):
                    return f"{raw[:4]}/{raw[5:7]}"
        except Exception: pass
    if m := _DATE_RE.search(p.name):
        return f"{m.group(1)}/{m.group(2)}"
    dt = datetime.fromtimestamp(p.stat().st_mtime)
    return f"{dt.year:04d}/{dt.month:02d}"

def _category_of(ext: str) -> str:
    e = ext.lower()
    for cat, exts in TYPE_MAP:
        if e in exts: return cat
    return "Other"

def build_rule_plan(username: str, is_admin: bool, common_write: bool, rule: dict) -> dict:
    """Dry-runs a declarative organization rule and returns a reviewable Staged Plan (touches zero files)."""
    kind = rule.get("kind") or "photo_date"
    src_sp = get_space(rule["src_space"], username, is_admin, common_write)
    dst_sp = get_space(rule.get("dst_space") or rule["src_space"], username, is_admin, common_write)
    src_sub = str(rule.get("src_sub") or "").strip("/")
    dst_sub = str(rule.get("dst_sub") or "").strip("/")
    action = "copy" if rule.get("action") == "copy" else "move"
    base_dir = safe_path(src_sp, src_sub)
    if not base_dir.is_dir(): raise FileNotFoundError(f"source folder not found: {src_sub or '/'}")
    ops = []
    if kind == "photo_date":
        exts = IMAGE_EXTS | VIDEO_EXTS
        for f in sorted(base_dir.rglob("*")):
            if not f.is_file() or TRASH_DIR in f.parts or f.suffix.lower() not in exts: continue
            rel = f.relative_to(src_sp["path"].resolve()).as_posix()
            ym = _exif_date(f)
            dst = "/".join(x for x in (dst_sub, ym, f.name) if x)
            if dst_sp["id"] == src_sp["id"] and rel == dst: continue
            ops.append({"action": action, "src_space": src_sp["id"], "src": rel, "dst_space": dst_sp["id"], "dst": dst, "size": f.stat().st_size, "why": f"date {ym}"})
    elif kind == "by_type":
        for f in sorted(base_dir.iterdir()):
            if not f.is_file() or f.name.startswith("."): continue
            rel = f.relative_to(src_sp["path"].resolve()).as_posix()
            cat = _category_of(f.suffix)
            dst = "/".join(x for x in (dst_sub, cat, f.name) if x)
            if dst_sp["id"] == src_sp["id"] and rel == dst: continue
            ops.append({"action": action, "src_space": src_sp["id"], "src": rel, "dst_space": dst_sp["id"], "dst": dst, "size": f.stat().st_size, "why": f"type {cat}"})
    else:
        raise ValueError(f"unsupported rule kind: {kind}")
    return stage_plan(username, rule.get("name") or f"{kind}: {src_sp['label']}", ops, about=f"Rule {kind} ({action}): {src_sp['label']}/{src_sub} -> {dst_sp['label']}/{dst_sub}")

def build_backup_plan(username: str, is_admin: bool, common_write: bool, a_ref: str, b_ref: str, by: str = "content", include_changed: bool = True) -> dict:
    """From a manifest comparison (a -> b), stages copying files missing from b (and optionally changed files) to b."""
    (ra, sa), (rb, sb) = tuple(a_ref.split("|", 1)), tuple(b_ref.split("|", 1))
    if ra == "@imported" or rb == "@imported": raise ValueError("backup copy requires two live local drives/roots")
    sp_a = get_space(ra, username, is_admin, common_write)
    sp_b = get_space(rb, username, is_admin, common_write)
    ma, mb = manifest(ra, sa), manifest(rb, sb)
    diff = compare(ma, mb, by)
    want = list(diff.get("only_a") or []) if by == "content" else list(diff.get("removed") or []) + (list(diff.get("changed") or []) if include_changed else [])
    ops = [{"action": "copy", "src_space": sp_a["id"], "src": rel, "dst_space": sp_b["id"], "dst": rel, "size": ma[rel][0], "why": f"missing in {sp_b['label']}"} for rel in want]
    return stage_plan(username, f"Backup sync: {sp_a['label']} -> {sp_b['label']}", ops, about=f"Copy {len(ops)} file(s) from {sp_a['label']} to {sp_b['label']} ({by} diff, SHA-256 verified)", verify_hash=True)

def build_dedupe_plan(username: str, is_admin: bool, common_write: bool, scan_key: str, sid: str, keep_rule: str = "shortest", prefer_prefix: str = "") -> dict:
    """Stages moving redundant duplicate copies to reversible .fms_trash/ based on an explicit keep policy."""
    sp = get_space(scan_key, username, is_admin, common_write)
    m = manifest(scan_key, sid)
    groups = duplicates(m)
    pref = prefer_prefix.strip("/")
    def rank(p: str):
        in_pref = 0 if (pref and (p == pref or p.startswith(pref + "/"))) else 1
        if keep_rule == "oldest": return (in_pref, m[p][1], len(p), p)
        if keep_rule == "newest": return (in_pref, -m[p][1], len(p), p)
        return (in_pref, len(p), m[p][1], p)
    ops = []
    for g in groups:
        ordered = sorted(g, key=rank)
        keeper = ordered[0]
        for dup in ordered[1:]:
            ops.append({"action": "trash", "src_space": sp["id"], "src": dup, "size": m[dup][0], "why": f"duplicate of {keeper}"})
    return stage_plan(username, f"Dedupe trash: {sp['label']} ({keep_rule})", ops, about=f"Move {len(ops)} duplicate file(s) to reversible Trash (keeps 1 copy per group; rule: {keep_rule})")
