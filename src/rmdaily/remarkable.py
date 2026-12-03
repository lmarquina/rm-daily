"""reMarkable cloud adapter: rmapi v0.0.35 subprocess wrapper + token in macOS Keychain.

Operations: ensure_folder, upload (never overwrites), list_folder, stat, download raw (.rmdoc zip),
parse pages (stable cPages ids), per-page ink hashes. Rendering lives in render/ink.py.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
import os
import shutil
import subprocess
import tempfile
import zipfile
from dataclasses import dataclass
from pathlib import Path

from .config import REPO_ROOT

RMAPI = REPO_ROOT / "bin" / "rmapi"
RMAPI_VERSION = "v0.0.35"
KEYCHAIN_SERVICE = "rm-daily.rmapi"
KEYCHAIN_ACCOUNT = "rmapi.conf"


class RemarkableError(RuntimeError):
    pass


class NotPaired(RemarkableError):
    pass


# ---------------- token handling (Keychain) ----------------

def _keyring():
    import keyring

    return keyring


def token_in_keychain() -> bool:
    return bool(_keyring().get_password(KEYCHAIN_SERVICE, KEYCHAIN_ACCOUNT))


def import_token_file(path: Path, delete: bool = True) -> None:
    """Move an rmapi.conf created by interactive pairing into the Keychain."""
    data = path.read_text()
    if "devicetoken" not in data.lower():
        raise RemarkableError("file does not look like an rmapi config (no devicetoken)")
    _keyring().set_password(KEYCHAIN_SERVICE, KEYCHAIN_ACCOUNT, data)
    if delete:
        path.unlink()


class _TokenFile:
    """Materialize the token to a private temp file for one rmapi call; persist refreshes back."""

    def __enter__(self):
        data = _keyring().get_password(KEYCHAIN_SERVICE, KEYCHAIN_ACCOUNT)
        if not data:
            raise NotPaired("reMarkable not paired: run `rm-daily rm pair` instructions")
        self.dir = tempfile.mkdtemp(prefix="rmd-")
        os.chmod(self.dir, 0o700)
        self.path = Path(self.dir) / "rmapi.conf"
        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w") as f:
            f.write(data)
        self.original = data
        return self.path

    def __exit__(self, *exc):
        try:
            new = self.path.read_text() if self.path.exists() else ""
            if new and new != self.original and "devicetoken" in new.lower():
                _keyring().set_password(KEYCHAIN_SERVICE, KEYCHAIN_ACCOUNT, new)
        finally:
            shutil.rmtree(self.dir, ignore_errors=True)


def _run(args: list[str], cwd: Path | None = None, timeout: int = 180) -> str:
    if not RMAPI.exists():
        raise RemarkableError(f"rmapi binary missing at {RMAPI}")
    with _TokenFile() as conf:
        env = {"PATH": "/usr/bin:/bin", "HOME": os.environ.get("HOME", ""), "RMAPI_CONFIG": str(conf),
               "RMAPI_CACHE": str(Path(tempfile.gettempdir()) / "rmd-cache")}
        p = _run_guarded([str(RMAPI), "-ni", *args], cwd, env, timeout)
    rc, out = p
    if rc != 0 and ("missing token" in out or "not asking" in out or "401" in out):
        raise NotPaired("reMarkable token missing or rejected; re-pair with a new one-time code")
    if rc != 0:
        raise RemarkableError(f"rmapi {args[0]} failed ({rc}): {_scrub(out)[-800:]}")
    return out


def _run_guarded(cmd, cwd, env, timeout) -> tuple[int, str]:
    """Run rmapi; kill it at once if it falls back to the interactive pairing prompt
    (with no valid token it loops forever asking for a one-time code)."""
    import selectors
    import time

    proc = subprocess.Popen(cmd, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, bufsize=1)
    buf, deadline = [], time.monotonic() + timeout
    sel = selectors.DefaultSelector()
    sel.register(proc.stdout, selectors.EVENT_READ)
    try:
        while True:
            if time.monotonic() > deadline:
                proc.kill()
                raise RemarkableError(f"rmapi {cmd[2]} timed out after {timeout}s")
            if not sel.select(timeout=1):
                if proc.poll() is not None:
                    break
                continue
            line = proc.stdout.readline()
            if not line:
                if proc.poll() is not None:
                    break
                continue
            if "one-time code" in line.lower():
                proc.kill()
                raise NotPaired("reMarkable token missing or rejected; re-pair with a new one-time code")
            buf.append(line)
        rest = proc.stdout.read()
        if rest:
            buf.append(rest)
        return proc.wait(timeout=10), "".join(buf)
    finally:
        if proc.poll() is None:
            proc.kill()
        sel.close()


def _scrub(s: str) -> str:
    import re

    return re.sub(r"eyJ[\w-]+\.[\w-]+\.[\w-]+", "<jwt>", s)


# ---------------- cloud operations ----------------

@dataclass
class Entry:
    id: str
    name: str
    type: str  # DocumentType | CollectionType
    parent: str
    modified: str
    raw: dict


def ls(path: str = "/", with_ids: bool = True) -> list[Entry]:
    """List a folder. rmapi v0.0.35 has no JSON listing, so parse `[f]/[d]\\tname`
    lines and, when IDs are needed, `stat` each entry (stat does return JSON)."""
    out = _run(["ls", path])
    base = "/" + path.strip("/")
    entries = []
    for line in out.splitlines():
        if not (line.startswith("[f]\t") or line.startswith("[d]\t")):
            continue
        kind, name = line[1], line[4:]
        if kind == "d" and name == "trash" and base == "/":
            continue
        typ = "CollectionType" if kind == "d" else "DocumentType"
        if with_ids:
            d = stat(f"{base.rstrip('/')}/{name}")
            e = _entry(d)
            entries.append(Entry(e.id, e.name or name, e.type or typ, e.parent, e.modified, d))
        else:
            entries.append(Entry("", name, typ, "", "", {}))
    return entries


_LS_LONG = re.compile(r"^([A-Z][a-z]{2})\s+(\d{1,2})\s+(\d{4})\s+(\d{2}):(\d{2})\s{2}(.+?)$")


def ls_times(path: str = "/") -> dict[str, str]:
    """One cloud call: {document name: last-modified 'YYYY-MM-DD HH:MM' (local time, minute resolution)} for a folder.
    Used for change detection, so polling costs one request per folder instead of one per document."""
    out = {}
    for line in _run(["ls", "-l", path]).splitlines():
        m = _LS_LONG.match(line.rstrip())
        if not m or m.group(6).endswith("/"):
            continue  # folders end with '/'
        mon, day, year, hh, mm, name = m.groups()
        try:
            stamp = datetime.strptime(f"{mon} {day} {year} {hh}:{mm}", "%b %d %Y %H:%M").strftime("%Y-%m-%d %H:%M")
        except ValueError:
            stamp = f"{mon} {day} {year} {hh}:{mm}"
        out[name] = stamp
    return out


def _entry(d: dict) -> Entry:
    g = lambda *ks: next((d[k] for k in ks if k in d), "")  # noqa: E731
    return Entry(id=g("id", "ID"), name=g("name", "VissibleName", "VisibleName"), type=g("type", "Type"),
                 parent=g("parent", "Parent"), modified=g("modifiedClient", "ModifiedClient", "lastModified"), raw=d)


def stat(path: str) -> dict:
    out = _run(["stat", path])
    start = out.find("{")
    return json.loads(out[start:]) if start >= 0 else {"raw": out}


def ensure_folder(path: str) -> None:
    """mkdir -p (rmapi mkdir creates one level per call)."""
    parts = [p for p in path.strip("/").split("/") if p]
    cur = ""
    for part in parts:
        parent = cur or "/"
        names = {e.name for e in ls(parent, with_ids=False) if "Collection" in e.type}
        cur = f"{cur}/{part}"
        if part not in names:
            _run(["mkdir", cur])


def upload(pdf: Path, folder: str, visible_name: str) -> Entry:
    """Upload a PDF under a new visible name. Refuses to overwrite an existing document."""
    ensure_folder(folder)
    existing = {e.name: e for e in ls("/" + folder.strip("/"), with_ids=False)}
    if visible_name in existing:
        raise RemarkableError(f"refusing to overwrite existing tablet document '{folder}/{visible_name}'")
    with tempfile.TemporaryDirectory(prefix="rmd-up-") as td:
        tmp = Path(td) / f"{visible_name}.pdf"
        shutil.copyfile(pdf, tmp)
        _run(["put", str(tmp), "/" + folder.strip("/")], timeout=300)
    after = {e.name: e for e in ls("/" + folder.strip("/"))}
    if visible_name not in after:
        raise RemarkableError("upload reported success but document not listed")
    return after[visible_name]


def move(doc_path: str, dest_folder: str) -> None:
    """Move a document to another folder (metadata only: its pages and ink travel with it)."""
    ensure_folder(dest_folder)
    _run(["mv", doc_path, "/" + dest_folder.strip("/")])


def download(doc_path: str, dest_dir: Path) -> Path:
    """`rmapi get` → raw archive (.rmdoc/.zip) with .content/.metadata/.pdf/<page>.rm. Returns archive path."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="rmd-get-") as td:
        _run(["get", doc_path], cwd=Path(td), timeout=300)
        files = [p for p in Path(td).iterdir() if p.is_file()]
        if not files:
            raise RemarkableError("rmapi get produced no file")
        src = max(files, key=lambda p: p.stat().st_size)
        h = hashlib.sha256(src.read_bytes()).hexdigest()[:16]
        out = dest_dir / f"{h}{src.suffix or '.zip'}"
        shutil.copyfile(src, out)
    return out


# ---------------- archive parsing ----------------

@dataclass
class PageInk:
    rm_page_id: str
    order: int  # current position on tablet
    pdf_page: int | None  # 0-based source page (redir); None for inserted blank page
    deleted: bool
    rm_bytes: bytes | None  # None = no ink file

    @property
    def ink_hash(self) -> str:
        return hashlib.sha256(self.rm_bytes).hexdigest() if self.rm_bytes else "empty"


@dataclass
class DocArchive:
    doc_id: str
    content: dict
    metadata: dict
    pdf_bytes: bytes | None
    pages: list[PageInk]

    @property
    def doc_hash(self) -> str:
        h = hashlib.sha256()
        for p in self.pages:
            h.update(f"{p.rm_page_id}:{p.order}:{p.deleted}:{p.ink_hash}".encode())
        return h.hexdigest()


def parse_archive(path: Path) -> DocArchive:
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        content_name = next(n for n in names if n.endswith(".content"))
        doc_id = Path(content_name).stem
        content = json.loads(z.read(content_name))
        meta_name = next((n for n in names if n.endswith(".metadata")), None)
        metadata = json.loads(z.read(meta_name)) if meta_name else {}
        pdf_name = next((n for n in names if n.endswith(".pdf")), None)
        pdf_bytes = z.read(pdf_name) if pdf_name else None
        rm_files = {Path(n).stem: n for n in names if n.endswith(".rm")}
        pages = []
        cp = (content.get("cPages") or {}).get("pages")
        if cp:
            keyed = []
            for pos, pg in enumerate(cp):
                idx = ((pg.get("idx") or {}).get("value")) or ""
                keyed.append((idx, pos, pg))
            keyed.sort(key=lambda t: (t[0], t[1]))
            order = 0
            for idx, pos, pg in keyed:
                deleted = bool((pg.get("deleted") or {}).get("value"))
                redir = (pg.get("redir") or {}).get("value")
                pid = pg["id"]
                pages.append(PageInk(pid, -1 if deleted else order, redir, deleted,
                                     z.read(rm_files[pid]) if pid in rm_files else None))
                if not deleted:
                    order += 1
        else:  # older format: "pages": [ids]
            for i, pid in enumerate(content.get("pages") or []):
                pages.append(PageInk(pid, i, i, False, z.read(rm_files[pid]) if pid in rm_files else None))
    return DocArchive(doc_id, content, metadata, pdf_bytes, pages)


def status() -> dict:
    """Cheap health check used by the dashboard."""
    s = {"binary": RMAPI.exists(), "version": RMAPI_VERSION, "paired": False, "error": None}
    try:
        s["paired"] = token_in_keychain()
        if s["paired"]:
            ls("/")
            s["reachable"] = True
    except Exception as e:  # noqa: BLE001
        s["error"] = _scrub(str(e))[:300]
        s["reachable"] = False
    return s
