"""Schema-validated workspace configuration (config/workspace.yaml)."""
from __future__ import annotations

import os
from datetime import time
from pathlib import Path
from typing import Literal
from zoneinfo import ZoneInfo

import yaml
from pydantic import BaseModel, Field, field_validator, model_validator

CONFIG_SCHEMA_VERSION = 1
REPO_ROOT = Path(__file__).resolve().parents[2]

ArtifactType = Literal["briefing", "morning", "evening", "todo"]
ARTIFACT_TYPES: tuple[ArtifactType, ...] = ("briefing", "morning", "evening", "todo")


class SourceBinding(BaseModel):
    """An explicit binding from a logical source to a real account/route."""

    id: str
    provider: Literal["google_calendar", "gmail", "claude_code_sessions", "cowork_sessions", "chatgpt_export", "claude_export", "handwriting", "prior_artifacts", "fixture"]
    enabled: bool = True
    # How we reach it. "claude_connector" = claude.ai connector used via headless claude -p.
    route: Literal["claude_connector", "local_files", "file_drop", "internal", "fixture"]
    account_label: str = ""  # human label only, never a credential
    params: dict = Field(default_factory=dict)
    lookback_hours: int = 24
    lookahead_hours: int = 36


class ArtifactConfig(BaseModel):
    enabled: bool = True
    ready_at: time
    page_limit: int = Field(2, ge=1, le=6)
    modules: dict[str, bool] = Field(default_factory=dict)
    sources: list[str] = Field(default_factory=list)  # SourceBinding ids


class ScheduleConfig(BaseModel):
    paused: bool = False
    # Generation starts this many minutes before ready_at so the document is on the tablet on time.
    lead_minutes: int = Field(20, ge=0, le=180)
    ingest_poll_minutes: int = Field(10, ge=2, le=120)
    stability_window_seconds: int = Field(90, ge=0, le=3600)


class LayoutConfig(BaseModel):
    direction: Literal["ledger", "margin"] = "ledger"
    orientation: Literal["portrait", "landscape"] = "portrait"
    color_accent: bool = True
    letterhead: bool = True


class TodoConfig(BaseModel):
    """The to-do list lives at <project_root>/todo/todo.json (see todo.py)."""
    enabled: bool = False
    # keep exactly one to-do sheet in view: older ones move here (with their ink) when a new one is published.
    # None = "<top tablet folder>/Archive", e.g. Daily/Archive
    archive_folder: str | None = None
    # page 2 onward: full = roomy, by category; compact = two columns by category + index; by_date = due-date groups + index
    layout: Literal["full", "compact", "by_date"] = "full"
    max_pages: int | None = None  # None = print every open item (no "N more not shown")
    max_today: int = Field(14, ge=1, le=40)
    checkin_at: time = time(15, 0)


class ModelConfig(BaseModel):
    backend: Literal["claude_cli", "none"] = "claude_cli"
    claude_bin: str = "~/.local/bin/claude"
    compose_model: str = "sonnet"
    extract_model: str = "opus"
    timeout_seconds: int = 600


class WorkspaceConfig(BaseModel):
    schema_version: int = CONFIG_SCHEMA_VERSION
    workspace_id: str = Field(pattern=r"^[a-z0-9][a-z0-9-]{2,40}$")
    display_name: str = "Daily"
    owner_label: str = "Luis"
    timezone: str = "America/Denver"
    follow_host_timezone: bool = True
    project_root: Path  # exported human-readable files (safe to point Cowork at)
    state_dir: Path  # live SQLite + raw downloads; keep out of Drive sync dirs
    remarkable_folder: str = "Daily/{yyyy}-{mm}"
    interests: list[str] = Field(default_factory=list)
    priorities: list[str] = Field(default_factory=list)
    tone: str = "plain, warm, restrained; not preachy; not productivity-obsessed"
    schedule: ScheduleConfig = Field(default_factory=ScheduleConfig)
    layout: LayoutConfig = Field(default_factory=LayoutConfig)
    model: ModelConfig = Field(default_factory=ModelConfig)
    todo: TodoConfig = Field(default_factory=TodoConfig)
    sources: list[SourceBinding]
    artifacts: dict[ArtifactType, ArtifactConfig]

    @field_validator("timezone")
    @classmethod
    def _tz(cls, v: str) -> str:
        ZoneInfo(v)
        return v

    @field_validator("project_root", "state_dir", mode="before")
    @classmethod
    def _expand(cls, v):
        p = Path(os.path.expanduser(str(v)))
        return p if p.is_absolute() else (REPO_ROOT / p)

    @model_validator(mode="after")
    def _check(self):
        ids = [s.id for s in self.sources]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate source ids")
        for name, a in self.artifacts.items():
            for sid in a.sources:
                if sid not in ids:
                    raise ValueError(f"artifact {name} references unknown source {sid}")
        sp, pr = str(self.state_dir), str(self.project_root)
        for bad in ("Google Drive", "GoogleDrive", "CloudStorage", "Dropbox", "OneDrive", "Mobile Documents"):
            if bad in sp:
                raise ValueError("state_dir (live SQLite) must not be inside a cloud-sync folder")
        if sp == pr:
            raise ValueError("state_dir and project_root must differ")
        return self

    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    def source(self, sid: str) -> SourceBinding:
        return next(s for s in self.sources if s.id == sid)

    def rm_folder_for(self, local_date) -> str:
        return self.remarkable_folder.format(yyyy=f"{local_date:%Y}", mm=f"{local_date:%m}")


def default_config_path(profile: str = "prod") -> Path:
    env = os.environ.get("RMDAILY_CONFIG")
    if env:
        return Path(env)
    return REPO_ROOT / "config" / ("workspace.yaml" if profile == "prod" else f"workspace.{profile}.yaml")


def load_config(path: Path | None = None, profile: str = "prod") -> WorkspaceConfig:
    path = path or default_config_path(profile)
    data = yaml.safe_load(path.read_text())
    return WorkspaceConfig.model_validate(data)


def save_config(cfg: WorkspaceConfig, path: Path) -> None:
    data = cfg.model_dump(mode="json")
    tmp = path.with_suffix(".tmp")
    tmp.write_text(yaml.safe_dump(data, sort_keys=False, allow_unicode=True))
    WorkspaceConfig.model_validate(yaml.safe_load(tmp.read_text()))  # validate before replace
    tmp.replace(path)


def json_schema() -> dict:
    return WorkspaceConfig.model_json_schema()
