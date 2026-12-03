"""Test harness: isolated config/dirs, in-memory fake reMarkable cloud, deterministic fake extractor.
These are FIXTURES: they test our logic, not the real cloud or real handwriting."""
from __future__ import annotations

import hashlib
import json
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

import pytest
import yaml

sys.path.insert(0, str(Path(__file__).parent / "fixtures"))
import rmfixture as F  # noqa: E402

from rmdaily import ingest as ingest_mod  # noqa: E402
from rmdaily import remarkable  # noqa: E402
from rmdaily.config import REPO_ROOT, WorkspaceConfig  # noqa: E402


@pytest.fixture
def cfg(tmp_path) -> WorkspaceConfig:
    data = yaml.safe_load((REPO_ROOT / "config" / "workspace.test.yaml").read_text())
    data.update({"workspace_id": "pytest-ws", "project_root": str(tmp_path / "Daily"), "state_dir": str(tmp_path / "state"),
                 "remarkable_folder": "PyTest/{yyyy}-{mm}"})
    data["model"]["backend"] = "none"
    data["schedule"]["stability_window_seconds"] = 0
    data["todo"]["enabled"] = False  # to-do tests opt in (see test_todo_sheet.py)
    for s in data["sources"]:
        if s["provider"] in ("google_calendar", "gmail", "claude_code_sessions", "cowork_sessions", "chatgpt_export", "claude_export"):
            s["enabled"] = False
    return WorkspaceConfig.model_validate(data)


class FakeCloud:
    def __init__(self):
        self.docs: dict[str, dict] = {}
        self.fail_upload = False
        self.uploads = 0
        self.moves = []

    def _touch(self, d):
        d["modified"] = datetime.now(timezone.utc).isoformat() + f"#{uuid.uuid4().hex[:6]}"

    def upload(self, pdf: Path, folder: str, name: str):
        if self.fail_upload:
            raise remarkable.RemarkableError("simulated outage")
        for d in self.docs.values():
            if d["folder"] == folder and d["name"] == name:
                raise remarkable.RemarkableError("refusing to overwrite")
        did = str(uuid.uuid4())
        import pypdfium2 as pdfium

        n = len(pdfium.PdfDocument(str(pdf)))
        d = {"id": did, "name": name, "folder": folder, "pdf": pdf.read_bytes(),
             "pages": [{"id": str(uuid.uuid4()), "idx": f"b{chr(97 + i)}", "redir": i, "rm": None} for i in range(n)]}
        self._touch(d)
        self.docs[did] = d
        self.uploads += 1
        return remarkable.Entry(did, name, "DocumentType", folder, d["modified"], {})

    def move(self, doc_path, dest_folder):
        folder, name = doc_path.strip("/").rsplit("/", 1)
        d = next(x for x in self.docs.values() if x["folder"] == folder and x["name"] == name)
        d["folder"] = dest_folder.strip("/")
        self.moves.append((name, d["folder"]))

    def ls_times(self, path):
        f = path.strip("/")
        return {d["name"]: d["modified"] for d in self.docs.values() if d["folder"] == f}

    def ls(self, path, with_ids=True):
        f = path.strip("/")
        return [remarkable.Entry(d["id"], d["name"], "DocumentType", f, d["modified"], {}) for d in self.docs.values() if d["folder"] == f]

    def download(self, doc_path, dest_dir: Path):
        folder, name = doc_path.strip("/").rsplit("/", 1)
        d = next(x for x in self.docs.values() if x["folder"] == folder and x["name"] == name)
        out = dest_dir / f"{uuid.uuid4().hex[:8]}.zip"
        return F.archive(d["id"], d["pdf"], d["pages"], out)

    # tablet-side actions
    def write(self, doc_id, page_no, lines):
        d = self.docs[doc_id]
        p = [x for x in d["pages"] if not x.get("deleted")][page_no]
        p["rm"] = F.page_rm(lines)
        self._touch(d)
        return p

    def insert_blank_page(self, doc_id, after_idx: str, lines):
        d = self.docs[doc_id]
        d["pages"].append({"id": str(uuid.uuid4()), "idx": after_idx + "m", "redir": None, "rm": F.page_rm(lines)})
        self._touch(d)


@pytest.fixture
def cloud(monkeypatch):
    c = FakeCloud()
    monkeypatch.setattr(remarkable, "upload", c.upload)
    monkeypatch.setattr(remarkable, "ls", c.ls)
    monkeypatch.setattr(remarkable, "download", c.download)
    monkeypatch.setattr(remarkable, "move", c.move)
    monkeypatch.setattr(remarkable, "ls_times", c.ls_times)
    return c


class FakeExtractor:
    """Returns scripted field results keyed by the page's ink-hash; records calls."""

    def __init__(self):
        self.script: dict[str, dict] = {}
        self.calls = 0

    def expect(self, rm_bytes: bytes, fields: dict):
        self.script[hashlib.sha256(rm_bytes).hexdigest()] = fields

    def __call__(self, cfg, art, page, png, pristine, prior):
        self.calls += 1
        raw = Path(png).read_bytes()  # ensure the annotated render exists
        assert len(raw) > 1000
        key = getattr(self, "_current_hash", None)
        fields = self.script.get(key, {})
        out = []
        for f in page["fields"]:
            r = fields.get(f["prompt_id"], {"state": "blank", "transcription": ""})
            out.append({"prompt_id": f["prompt_id"], "legibility": r.get("legibility", "clear"), **r})
        interp = fields.get("__interpretation__", [])  # scripted model inferences for this ink
        extra = fields.get("__extra_ink__", [])  # scripted handwriting outside the fields
        return {"fields": out, "extra_ink": extra, "full_transcription": "", "interpretation": interp}, "fake", {}


@pytest.fixture
def extractor(monkeypatch):
    fx = FakeExtractor()
    real = ingest_mod.extract_page

    def wrapped(con, cfg, pr):
        fx._current_hash = pr["ink_hash"]
        return real(con, cfg, pr)

    monkeypatch.setattr(ingest_mod, "_llm_extract", fx)
    monkeypatch.setattr(ingest_mod, "extract_page", wrapped)
    return fx


def manifest_fields(art_pdf: str, page=0) -> dict:
    m = json.loads(Path(art_pdf).with_suffix(".manifest.json").read_text())
    return {f["prompt_id"]: f for f in m["pages"][page]["fields"]}
