#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Minhas Fotos - Programa Local + Servidor de Rede Wi-Fi (v26 - Google Fotos Edition)
Formato de salvamento:
  1. Arquivo INI legivel (`galeria.ini` na pasta do programa e em `~/MinhasFotosDados/galeria.ini`)
  2. Registro do Windows (`HKEY_CURRENT_USER\\Software\\MinhasFotos`)
  3. Banco SQLite (`~/MinhasFotosDados/minhas_fotos.db`) + Cache de miniaturas em disco
  4. Sincronizacao automatica com o navegador (`POST /api/sync-folders`)
"""

import os
import sys
import io
import json
import time
import socket
import shutil
import hashlib
import subprocess
import gzip
import zlib
import sqlite3
import threading
import webbrowser
import configparser
import urllib.parse
from pathlib import Path
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from concurrent.futures import ThreadPoolExecutor

try:
    from PIL import Image, ImageOps
    HAS_PIL = True
except ImportError:
    HAS_PIL = False

BASE_DIR = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent
DATA_DIR = Path.home() / "MinhasFotosDados"
THUMBS_DIR = DATA_DIR / "thumbs_cache"
DB_PATH = DATA_DIR / "minhas_fotos.db"
INI_LOCAL = BASE_DIR / "galeria.ini"
INI_HOME = DATA_DIR / "galeria.ini"
BUNDLE_DIR = Path(getattr(sys, "_MEIPASS", BASE_DIR))
HTML_PATH = BUNDLE_DIR / "index.html"
VENDOR_DIR = BUNDLE_DIR / "vendor"

DATA_DIR.mkdir(parents=True, exist_ok=True)
THUMBS_DIR.mkdir(parents=True, exist_ok=True)

PORT = 8096
EXTS = {
    '.jpg', '.jpeg', '.png', '.gif', '.webp', '.avif', '.bmp', '.svg',
    '.heic', '.heif', '.jfif', '.tif', '.tiff', '.mp4', '.webm', '.mov', '.m4v'
}
VID_EXTS = {'.mp4', '.webm', '.mov', '.m4v'}
HAS_FFMPEG = shutil.which("ffmpeg") is not None

db_lock = threading.RLock()
scan_state = {
    "scanning": False,
    "scanned": 0,
    "total": 0,
    "ver": 0
}
photos_cache = {"ver": -1, "raw": b"", "gz": b""}
FP_VER = "2"


def invalidate_photos_cache():
    photos_cache["ver"] = -1
    photos_cache["raw"] = b""
    photos_cache["gz"] = b""


def get_local_ip():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ip = s.getsockname()[0]
        s.close()
        return ip
    except Exception:
        return "127.0.0.1"


class _SharedConn:
    """Conexao SQLite unica e compartilhada. Todo uso acontece sob db_lock."""
    def __init__(self, conn):
        self._c = conn

    def __getattr__(self, name):
        return getattr(self._c, name)

    def close(self):
        pass


_shared_conn = None


def get_db():
    global _shared_conn
    if _shared_conn is None:
        conn = sqlite3.connect(str(DB_PATH), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA synchronous=NORMAL;")
        conn.execute("PRAGMA cache_size=-65536;")
        conn.execute("PRAGMA temp_store=MEMORY;")
        conn.execute("PRAGMA mmap_size=268435456;")
        _shared_conn = _SharedConn(conn)
    return _shared_conn


def _read_winreg_folders():
    if os.name != "nt":
        return []
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\MinhasFotos", 0, winreg.KEY_READ) as k:
            val, _ = winreg.QueryValueEx(k, "Pastas")
            data = json.loads(val)
            return data if isinstance(data, list) else []
    except Exception:
        return []


def _write_winreg_folders(rows):
    if os.name != "nt":
        return
    try:
        import winreg
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, r"Software\MinhasFotos") as k:
            winreg.SetValueEx(k, "Pastas", 0, winreg.REG_SZ, json.dumps(rows, ensure_ascii=False))
    except Exception:
        pass


def _read_ini_file(ini_path):
    out = []
    if not ini_path.exists():
        return out
    try:
        cfg = configparser.ConfigParser()
        cfg.read(str(ini_path), encoding="utf-8")
        if "Pastas" in cfg:
            for key, val in cfg["Pastas"].items():
                p_str = val.strip().strip('"').strip("'")
                if p_str:
                    p = Path(p_str)
                    out.append({"name": p.name or key, "path": str(p.resolve()) if p.exists() else p_str})
    except Exception:
        pass
    return out


def _write_ini_file(ini_path, rows):
    try:
        cfg = configparser.ConfigParser()
        cfg["Pastas"] = {}
        for idx, item in enumerate(rows, 1):
            cfg["Pastas"][f"pasta_{idx}"] = item["path"]
        with open(ini_path, "w", encoding="utf-8") as f:
            cfg.write(f)
    except Exception:
        pass


def persist_all_folders(rows):
    """Salva a lista de pastas no INI local, INI do usuario, Registro do Windows e SQLite."""
    clean = []
    seen = set()
    for item in rows:
        raw_p = str(item.get("path", "")).strip().strip('"').strip("'")
        if not raw_p:
            continue
        p = Path(raw_p)
        res_str = str(p.resolve()) if p.exists() else raw_p
        low = res_str.lower()
        if low in seen:
            continue
        seen.add(low)
        name = item.get("name") or p.name or f"Pasta {len(clean)+1}"
        clean.append({"name": name, "path": res_str})

    with db_lock:
        conn = get_db()
        conn.execute("DELETE FROM folders")
        for it in clean:
            conn.execute("INSERT OR REPLACE INTO folders (name, path) VALUES (?, ?)", (it["name"], it["path"]))
        conn.commit()

    _write_ini_file(INI_LOCAL, clean)
    _write_ini_file(INI_HOME, clean)
    _write_winreg_folders(clean)
    return clean


def load_all_saved_folders():
    """Carrega e unifica pastas salvas do SQLite, INI local, INI home e Registro do Windows."""
    merged = []
    seen = set()

    def add_items(items):
        for it in items:
            raw_p = str(it.get("path", "")).strip().strip('"').strip("'")
            if not raw_p:
                continue
            p = Path(raw_p)
            res_str = str(p.resolve()) if p.exists() else raw_p
            low = res_str.lower()
            if low not in seen:
                seen.add(low)
                merged.append({"name": it.get("name") or p.name or "Fotos", "path": res_str})

    with db_lock:
        conn = get_db()
        db_rows = [{"name": r["name"], "path": r["path"]} for r in conn.execute("SELECT name, path FROM folders")]

    add_items(db_rows)
    add_items(_read_ini_file(INI_LOCAL))
    add_items(_read_ini_file(INI_HOME))
    add_items(_read_winreg_folders())

    if len(merged) != len(db_rows):
        persist_all_folders(merged)
    return merged


def init_db():
    with db_lock:
        conn = get_db()
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS folders (
            name TEXT PRIMARY KEY,
            path TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS photos (
            key TEXT PRIMARY KEY,
            root TEXT NOT NULL,
            rel TEXT NOT NULL,
            full_path TEXT NOT NULL,
            t INTEGER NOT NULL,
            r REAL NOT NULL,
            size INTEGER NOT NULL,
            mod INTEGER NOT NULL,
            lat REAL,
            lon REAL,
            fp TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_photos_t ON photos(t DESC);
        CREATE INDEX IF NOT EXISTS idx_photos_root ON photos(root);
        CREATE TABLE IF NOT EXISTS kv (
            k TEXT PRIMARY KEY,
            v TEXT NOT NULL
        );
        """)
        row = conn.execute("SELECT v FROM kv WHERE k = 'fp_ver'").fetchone()
        if not row or row["v"] != FP_VER:
            conn.execute("DELETE FROM photos")
            conn.execute("INSERT OR REPLACE INTO kv (k, v) VALUES ('fp_ver', ?)", (FP_VER,))
        conn.commit()
        scan_state["total"] = conn.execute("SELECT COUNT(*) FROM photos").fetchone()[0]

    saved = load_all_saved_folders()
    if not INI_LOCAL.exists():
        _write_ini_file(INI_LOCAL, saved)
    if not INI_HOME.exists():
        _write_ini_file(INI_HOME, saved)


def read_jpeg_exif_meta(filepath, size, mod):
    t_ms = int(mod * 1000)
    ratio = 1.45
    lat = None
    lon = None
    fp = f"{size:x}"

    try:
        with open(filepath, "rb") as f:
            head = f.read(65536)
        fp = f"{(zlib.crc32(head) ^ (size & 0xFFFFFFFF)) & 0xFFFFFFFF:x}"

        if HAS_PIL and filepath.suffix.lower() not in VID_EXTS:
            with Image.open(filepath) as im:
                w, h = im.size
                exif = im.getexif()
                if exif:
                    orient = exif.get(274, 1)
                    if orient in (5, 6, 7, 8):
                        w, h = h, w
                    dt_str = exif.get(36867) or exif.get(306)
                    if isinstance(dt_str, str) and len(dt_str) >= 19:
                        try:
                            tm = time.strptime(dt_str[:19], "%Y:%m:%d %H:%M:%S")
                            t_ms = int(time.mktime(tm) * 1000)
                        except Exception:
                            pass
                    gps_ifd = exif.get_ifd(34853) if hasattr(exif, "get_ifd") else None
                    if gps_ifd and 2 in gps_ifd and 4 in gps_ifd:
                        def dms_to_deg(vals):
                            return float(vals[0]) + float(vals[1]) / 60.0 + float(vals[2]) / 3600.0
                        la = dms_to_deg(gps_ifd[2])
                        lo = dms_to_deg(gps_ifd[4])
                        if gps_ifd.get(1) == 'S':
                            la = -la
                        if gps_ifd.get(3) == 'W':
                            lo = -lo
                        lat, lon = la, lo
                if h > 0:
                    ratio = min(3.0, max(0.4, w / h))
    except Exception:
        pass

    return t_ms, ratio, lat, lon, fp


def get_or_create_thumb(key, full_path):
    h = hashlib.sha1(key.encode("utf-8")).hexdigest()
    sub = THUMBS_DIR / h[:2]
    sub.mkdir(exist_ok=True)
    thumb_file = sub / f"{h}.jpg"
    if thumb_file.is_file():
        return thumb_file

    p = Path(full_path)
    if not p.is_file():
        return None

    ext = p.suffix.lower()
    if ext in VID_EXTS:
        if HAS_FFMPEG:
            try:
                subprocess.run(
                    [
                        "ffmpeg", "-y", "-ss", "00:00:01", "-i", str(p),
                        "-frames:v", "1", "-vf", "scale=360:360:force_original_aspect_ratio=decrease",
                        "-q:v", "5", str(thumb_file)
                    ],
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    timeout=12,
                    check=True
                )
                return thumb_file if thumb_file.is_file() else None
            except Exception:
                return None
        return None

    if HAS_PIL:
        try:
            with Image.open(p) as im:
                if im.format == "JPEG":
                    try:
                        im.draft("RGB", (360, 360))
                    except Exception:
                        pass
                im = ImageOps.exif_transpose(im)
                if im.mode not in ("RGB", "L"):
                    im = im.convert("RGB")
                im.thumbnail((360, 360), Image.Resampling.BILINEAR)
                im.save(thumb_file, "JPEG", quality=74)
            return thumb_file
        except Exception:
            return None
    return None


scan_pending = {"again": False}
thumb_state = {"running": False, "done": 0, "todo": 0}


def warm_thumbs():
    """Gera em segundo plano, em paralelo, as miniaturas que ainda nao existem."""
    if thumb_state["running"]:
        return
    thumb_state["running"] = True
    try:
        with db_lock:
            conn = get_db()
            rows = [(r["key"], r["full_path"]) for r in conn.execute(
                "SELECT key, full_path FROM photos ORDER BY t DESC")]
        todo = []
        for key, fpath in rows:
            if Path(fpath).suffix.lower() in VID_EXTS and not HAS_FFMPEG:
                continue
            h = hashlib.sha1(key.encode("utf-8")).hexdigest()
            if not (THUMBS_DIR / h[:2] / f"{h}.jpg").exists():
                todo.append((key, fpath))
        thumb_state["todo"] = len(todo)
        thumb_state["done"] = 0
        if not todo:
            return

        def job(item):
            try:
                get_or_create_thumb(item[0], item[1])
            except Exception:
                pass
            thumb_state["done"] += 1

        workers = min(12, max(2, (os.cpu_count() or 4) - 2))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            list(pool.map(job, todo))
        print(f"[MINIATURAS] {len(todo)} geradas", flush=True)
    finally:
        thumb_state["running"] = False


def scan_folders_background(target_root=None):
    if scan_state["scanning"]:
        scan_pending["again"] = True
        return
    scan_state["scanning"] = True
    scan_state["scanned"] = 0

    try:
        folders = load_all_saved_folders()
        if target_root:
            folders = [f for f in folders if f["name"] == target_root]

        for row in folders:
            root_name = row["name"]
            root_path = Path(row["path"])
            if not root_path.exists():
                print(f"[AVISO] Pasta nao encontrada, ignorada: {root_path}", flush=True)
                continue

            with db_lock:
                conn = get_db()
                existing = {
                    r["key"]: (r["size"], r["mod"])
                    for r in conn.execute("SELECT key, size, mod FROM photos WHERE root = ?", (root_name,))
                }

            seen_keys = set()
            to_process = []
            root_str = str(root_path)

            def walk_fast(cur_dir):
                try:
                    with os.scandir(cur_dir) as it:
                        for entry in it:
                            if entry.is_dir(follow_symlinks=False):
                                walk_fast(entry.path)
                            elif entry.is_file(follow_symlinks=False):
                                ext = os.path.splitext(entry.name)[1].lower()
                                if ext in EXTS:
                                    try:
                                        st = entry.stat()
                                    except OSError:
                                        continue
                                    rel = os.path.relpath(entry.path, root_str).replace("\\", "/")
                                    key = f"{root_name}/{rel}"
                                    seen_keys.add(key)
                                    scan_state["scanned"] += 1
                                    prev = existing.get(key)
                                    if not prev or prev[0] != st.st_size or prev[1] != int(st.st_mtime):
                                        to_process.append((key, root_name, rel, entry.path, st.st_size, int(st.st_mtime)))
                except (PermissionError, FileNotFoundError, OSError):
                    pass

            walk_fast(root_str)

            if to_process:
                def worker(item):
                    key, rname, rel, fpath, sz, mod = item
                    t_ms, ratio, lat, lon, fp = read_jpeg_exif_meta(Path(fpath), sz, mod)
                    return (key, rname, rel, fpath, t_ms, ratio, sz, mod, lat, lon, fp)

                with ThreadPoolExecutor(max_workers=min(24, max(6, (os.cpu_count() or 4) * 2))) as pool:
                    batch = []
                    for res in pool.map(worker, to_process):
                        batch.append(res)
                        if len(batch) >= 100:
                            with db_lock:
                                conn = get_db()
                                conn.executemany(
                                    "INSERT OR REPLACE INTO photos (key, root, rel, full_path, t, r, size, mod, lat, lon, fp) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                                    batch
                                )
                                conn.commit()
                                scan_state["total"] = conn.execute("SELECT COUNT(*) FROM photos").fetchone()[0]
                            scan_state["ver"] += 1
                            batch.clear()
                    if batch:
                        with db_lock:
                            conn = get_db()
                            conn.executemany(
                                "INSERT OR REPLACE INTO photos (key, root, rel, full_path, t, r, size, mod, lat, lon, fp) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                                batch
                            )
                            conn.commit()
                            scan_state["total"] = conn.execute("SELECT COUNT(*) FROM photos").fetchone()[0]
                        scan_state["ver"] += 1

            removed = [k for k in existing.keys() if k not in seen_keys]
            if removed:
                with db_lock:
                    conn = get_db()
                    conn.executemany("DELETE FROM photos WHERE key = ?", [(k,) for k in removed])
                    conn.commit()
                    scan_state["total"] = conn.execute("SELECT COUNT(*) FROM photos").fetchone()[0]
                scan_state["ver"] += 1
                invalidate_photos_cache()
    finally:
        scan_state["ver"] += 1
        scan_state["scanning"] = False
        if scan_pending["again"]:
            scan_pending["again"] = False
            threading.Thread(target=scan_folders_background, daemon=True).start()
        else:
            threading.Thread(target=warm_thumbs, daemon=True).start()
        print(f"[SCAN CONCLUIDO] Total de fotos no banco: {scan_state['total']}", flush=True)


def pick_folder_dialog():
    try:
        import tkinter as tk
        from tkinter import filedialog
        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        folder = filedialog.askdirectory(title="Selecione a pasta com suas fotos e vídeos")
        root.destroy()
        if folder:
            return folder
    except Exception:
        pass
    if os.name == "nt":
        try:
            ps = (
                "Add-Type -AssemblyName System.Windows.Forms;"
                "$f = New-Object System.Windows.Forms.FolderBrowserDialog;"
                "$f.Description = 'Selecione a pasta com suas fotos e videos';"
                "if ($f.ShowDialog() -eq 'OK') { Write-Output $f.SelectedPath }"
            )
            out = subprocess.check_output(["powershell", "-NoProfile", "-Command", ps], text=True).strip()
            if out:
                return out
        except Exception:
            pass
    return None


class GalleryHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args):
        pass

    def send_json(self, obj, status=200):
        raw = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if path == "/" or path == "/index.html":
            raw = HTML_PATH.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)
            return

        if path.startswith("/vendor/"):
            rel = urllib.parse.unquote(path[len("/vendor/"):])
            fp = (VENDOR_DIR / rel).resolve()
            try:
                fp.relative_to(VENDOR_DIR.resolve())
            except ValueError:
                self.send_error(403)
                return
            if not fp.is_file():
                self.send_error(404)
                return
            data = fp.read_bytes()
            ctype = "application/javascript" if fp.suffix == ".js" else ("application/json" if fp.suffix == ".json" else "application/octet-stream")
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "public, max-age=604800")
            self.end_headers()
            self.wfile.write(data)
            return

        if path == "/api/preview":
            key = qs.get("key", [""])[0]
            try:
                size = max(320, min(2000, int(qs.get("size", ["1280"])[0])))
            except ValueError:
                size = 1280
            with db_lock:
                conn = get_db()
                row = conn.execute("SELECT full_path FROM photos WHERE key = ?", (key,)).fetchone()
            if not row or not HAS_PIL or not Path(row["full_path"]).is_file():
                self.send_error(404)
                return
            try:
                with Image.open(row["full_path"]) as im:
                    if im.format == "JPEG":
                        try:
                            im.draft("RGB", (size, size))
                        except Exception:
                            pass
                    im = ImageOps.exif_transpose(im)
                    if im.mode != "RGB":
                        im = im.convert("RGB")
                    im.thumbnail((size, size), Image.Resampling.LANCZOS)
                    buf = io.BytesIO()
                    im.save(buf, "JPEG", quality=88)
                data = buf.getvalue()
            except Exception:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", "image/jpeg")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(data)
            return

        if path == "/api/status":
            folders = load_all_saved_folders()
            with db_lock:
                conn = get_db()
                total = conn.execute("SELECT COUNT(*) FROM photos").fetchone()[0]
            ip = get_local_ip()
            self.send_json({
                "scanning": scan_state["scanning"],
                "scanned": scan_state["scanned"],
                "total": total,
                "ver": scan_state["ver"],
                "thumbs_todo": max(0, thumb_state["todo"] - thumb_state["done"]) if thumb_state["running"] else 0,
                "folders": folders,
                "ini_path": str(INI_LOCAL),
                "network_url": f"http://{ip}:{PORT}"
            })
            return

        if path == "/api/photos":
            ver = scan_state["ver"]
            if photos_cache["ver"] != ver:
                with db_lock:
                    conn = get_db()
                    rows = conn.execute(
                        "SELECT key, root, rel, t, r, size, mod, lat, lon, fp FROM photos ORDER BY t DESC"
                    ).fetchall()
                raw = json.dumps([dict(r) for r in rows], ensure_ascii=False, separators=(",", ":")).encode("utf-8")
                photos_cache.update(ver=ver, raw=raw, gz=gzip.compress(raw, 3))
            etag = f'"{photos_cache["ver"]}-{len(photos_cache["raw"])}"'
            if self.headers.get("If-None-Match") == etag:
                self.send_response(304)
                self.send_header("ETag", etag)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            use_gz = "gzip" in (self.headers.get("Accept-Encoding") or "")
            body = photos_cache["gz"] if use_gz else photos_cache["raw"]
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            if use_gz:
                self.send_header("Content-Encoding", "gzip")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("ETag", etag)
            self.send_header("Cache-Control", "no-cache")
            self.end_headers()
            self.wfile.write(body)
            return

        if path == "/api/folders":
            folders = load_all_saved_folders()
            with db_lock:
                conn = get_db()
                out = []
                for r in folders:
                    cnt = conn.execute("SELECT COUNT(*) FROM photos WHERE root = ?", (r["name"],)).fetchone()[0]
                    exists = os.path.isdir(r["path"])
                    out.append({"name": r["name"], "path": r["path"], "count": cnt, "exists": exists})
                total = conn.execute("SELECT COUNT(*) FROM photos").fetchone()[0]
            self.send_json({
                "folders": out,
                "total": total,
                "ini_path": str(INI_LOCAL),
                "network_url": f"http://{get_local_ip()}:{PORT}"
            })
            return

        if path == "/api/user":
            with db_lock:
                conn = get_db()
                row = conn.execute("SELECT v FROM kv WHERE k = 'user'").fetchone()
            self.send_json(json.loads(row["v"]) if row else {})
            return

        if path == "/api/meta":
            key = qs.get("key", [""])[0]
            with db_lock:
                conn = get_db()
                row = conn.execute("SELECT v FROM kv WHERE k = ?", (f"meta_{key}",)).fetchone()
            self.send_json(json.loads(row["v"]) if row else None)
            return

        if path == "/api/people":
            with db_lock:
                conn = get_db()
                row = conn.execute("SELECT v FROM kv WHERE k = 'people'").fetchone()
            self.send_json(json.loads(row["v"]) if row else [])
            return

        if path == "/api/thumb":
            key = qs.get("key", [""])[0]
            h = hashlib.sha1(key.encode("utf-8")).hexdigest()
            tfile = THUMBS_DIR / h[:2] / f"{h}.jpg"
            if not tfile.is_file():
                with db_lock:
                    conn = get_db()
                    row = conn.execute("SELECT full_path FROM photos WHERE key = ?", (key,)).fetchone()
                if not row:
                    self.send_error(404)
                    return
                tfile = get_or_create_thumb(key, row["full_path"])
            if tfile and tfile.is_file():
                data = tfile.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Content-Length", str(len(data)))
                self.send_header("Cache-Control", "public, max-age=2592000, immutable")
                self.end_headers()
                self.wfile.write(data)
            else:
                self.send_error(404)
            return

        if path == "/api/file":
            key = qs.get("key", [""])[0]
            with db_lock:
                conn = get_db()
                row = conn.execute("SELECT full_path FROM photos WHERE key = ?", (key,)).fetchone()
            if not row:
                self.send_error(404)
                return
            fpath = Path(row["full_path"])
            if not fpath.is_file():
                self.send_error(404)
                return

            ext = fpath.suffix.lower()
            ctype = {
                ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
                ".gif": "image/gif", ".webp": "image/webp", ".bmp": "image/bmp",
                ".svg": "image/svg+xml", ".mp4": "video/mp4", ".webm": "video/webm",
                ".mov": "video/quicktime", ".m4v": "video/mp4"
            }.get(ext, "application/octet-stream")

            file_size = fpath.stat().st_size
            range_hdr = self.headers.get("Range")
            if range_hdr and range_hdr.startswith("bytes="):
                parts = range_hdr.replace("bytes=", "").split("-")
                start = int(parts[0]) if parts[0] else 0
                end = int(parts[1]) if len(parts) > 1 and parts[1] else file_size - 1
                end = min(end, file_size - 1)
                length = max(0, end - start + 1)
                self.send_response(206)
                self.send_header("Content-Type", ctype)
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Range", f"bytes {start}-{end}/{file_size}")
                self.send_header("Content-Length", str(length))
                self.end_headers()
                with open(fpath, "rb") as f:
                    f.seek(start)
                    rem = length
                    while rem > 0:
                        chunk = f.read(min(1048576, rem))
                        if not chunk:
                            break
                        self.wfile.write(chunk)
                        rem -= len(chunk)
            else:
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Length", str(file_size))
                self.end_headers()
                with open(fpath, "rb") as f:
                    while True:
                        chunk = f.read(1048576)
                        if not chunk:
                            break
                        self.wfile.write(chunk)
            return

        self.send_error(404)

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        length = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(length).decode("utf-8")) if length > 0 else {}

        if path == "/api/pick-folder":
            folder = pick_folder_dialog()
            if not folder:
                self.send_json({"cancelled": True})
                return
            self._add_folder(folder)
            return

        if path == "/api/folders":
            folder = body.get("path", "").strip()
            if not folder:
                self.send_json({"error": "Informe o caminho da pasta."}, 400)
                return
            self._add_folder(folder)
            return

        if path == "/api/sync-folders":
            client_folders = body.get("folders", [])
            if isinstance(client_folders, list) and client_folders:
                cur = load_all_saved_folders()
                cur_paths = {f["path"].lower() for f in cur}
                added = False
                for cf in client_folders:
                    cp = str(cf.get("path", "")).strip().strip('"').strip("'")
                    if cp and os.path.isdir(cp) and str(Path(cp).resolve()).lower() not in cur_paths:
                        cur.append({"name": cf.get("name") or Path(cp).name or "Fotos", "path": str(Path(cp).resolve())})
                        added = True
                if added:
                    persist_all_folders(cur)
                    threading.Thread(target=scan_folders_background, daemon=True).start()
            self.send_json({"ok": True, "folders": load_all_saved_folders()})
            return

        if path == "/api/scan":
            threading.Thread(target=scan_folders_background, daemon=True).start()
            self.send_json({"ok": True})
            return

        if path == "/api/user":
            with db_lock:
                conn = get_db()
                conn.execute("INSERT OR REPLACE INTO kv (k, v) VALUES ('user', ?)", (json.dumps(body, ensure_ascii=False),))
                conn.commit()
            self.send_json({"ok": True})
            return

        if path == "/api/meta":
            key = body.get("key", "")
            val = body.get("value")
            if key:
                with db_lock:
                    conn = get_db()
                    conn.execute("INSERT OR REPLACE INTO kv (k, v) VALUES (?, ?)", (f"meta_{key}", json.dumps(val, ensure_ascii=False)))
                    conn.commit()
            self.send_json({"ok": True})
            return

        if path == "/api/people":
            with db_lock:
                conn = get_db()
                conn.execute("INSERT OR REPLACE INTO kv (k, v) VALUES ('people', ?)", (json.dumps(body, ensure_ascii=False),))
                conn.commit()
            self.send_json({"ok": True})
            return

        self.send_error(404)

    def do_DELETE(self):
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path == "/api/folders":
            length = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(length).decode("utf-8")) if length > 0 else {}
            name = body.get("name", "")
            cur = [f for f in load_all_saved_folders() if f["name"] != name]
            persist_all_folders(cur)
            with db_lock:
                conn = get_db()
                conn.execute("DELETE FROM photos WHERE root = ?", (name,))
                conn.commit()
                scan_state["total"] = conn.execute("SELECT COUNT(*) FROM photos").fetchone()[0]
            scan_state["ver"] += 1
            invalidate_photos_cache()
            self.send_json({"ok": True})
            return
        self.send_error(404)

    def _add_folder(self, folder_path):
        clean_path = str(folder_path).strip().strip('"').strip("'").strip()
        p = Path(clean_path)
        if not p.exists() or not p.is_dir():
            self.send_json({"error": f"Pasta não encontrada: {clean_path}"}, 400)
            return
        res_p = p.resolve()
        cur = load_all_saved_folders()
        for item in cur:
            if Path(item["path"]).resolve() == res_p:
                print(f"[INI + REGISTRO] Pasta ja cadastrada: {item['name']} -> {res_p}", flush=True)
                threading.Thread(target=scan_folders_background, args=(item["name"],), daemon=True).start()
                self.send_json({"ok": True, "name": item["name"], "folders": cur})
                return

        base_name = res_p.name or "Fotos"
        existing_names = {f["name"] for f in cur}
        name = base_name
        idx = 2
        while name in existing_names:
            name = f"{base_name} ({idx})"
            idx += 1

        cur.append({"name": name, "path": str(res_p)})
        saved = persist_all_folders(cur)
        print(f"[SALVO EM INI + REGISTRO + SQLITE] {name} -> {res_p}", flush=True)
        threading.Thread(target=scan_folders_background, args=(name,), daemon=True).start()
        self.send_json({"ok": True, "name": name, "folders": saved})


class QuietServer(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 256

    def handle_error(self, request, client_address):
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionError, BrokenPipeError, TimeoutError)):
            return
        super().handle_error(request, client_address)


def main():
    init_db()
    ip = get_local_ip()
    local_url = f"http://localhost:{PORT}"
    net_url = f"http://{ip}:{PORT}"
    folders = load_all_saved_folders()

    print("=" * 64)
    print("  MINHAS FOTOS - PROGRAMA LOCAL + REDE WI-FI (v26)")
    print("=" * 64)
    print(f"  No seu PC:         {local_url}")
    print(f"  Na sua rede Wi-Fi: {net_url}")
    print(f"  Arquivo INI:       {INI_LOCAL}")
    print(f"  Pastas salvas:     {len(folders)}")
    for f in folders:
        print(f"    - {f['name']}: {f['path']}")
    print("  Feche esta janela para encerrar o servidor.")
    print("=" * 64)

    if scan_state["total"] == 0 and folders:
        threading.Thread(target=scan_folders_background, daemon=True).start()
    else:
        threading.Thread(target=warm_thumbs, daemon=True).start()

    threading.Timer(0.8, lambda: webbrowser.open(local_url)).start()

    server = QuietServer(("0.0.0.0", PORT), GalleryHandler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nEncerrando Minhas Fotos...")
        server.server_close()


if __name__ == "__main__":
    main()
