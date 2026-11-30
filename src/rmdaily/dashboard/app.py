"""Minimal local admin dashboard (127.0.0.1 only). Status, settings, previews, run-now, review/corrections."""
from __future__ import annotations

import html
import json
import secrets
import threading
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse

from .. import scheduler
from ..config import ARTIFACT_TYPES, default_config_path, load_config, save_config

TOKEN = secrets.token_urlsafe(16)
CSS = """
:root{--bg:#f7f6f3;--fg:#1a1a1a;--mut:#666;--line:#ddd;--acc:#1e5a85;--warn:#a4442c;--card:#fff}
@media (prefers-color-scheme:dark){:root{--bg:#141414;--fg:#eee;--mut:#9a9a9a;--line:#333;--acc:#7fb3d9;--warn:#e08b74;--card:#1d1d1d}}
body{font:15px/1.45 -apple-system,system-ui,sans-serif;background:var(--bg);color:var(--fg);margin:0;padding:16px;max-width:1100px;margin:auto}
a{color:var(--acc)} h1{font-size:22px;margin:8px 0 4px} h2{font-size:16px;margin:22px 0 8px;border-bottom:1px solid var(--line);padding-bottom:4px}
.card{background:var(--card);border:1px solid var(--line);border-radius:8px;padding:12px;margin:8px 0}
table{border-collapse:collapse;width:100%} td,th{border-bottom:1px solid var(--line);padding:5px 6px;text-align:left;vertical-align:top;font-size:13px}
.warn{color:var(--warn);font-weight:600} .mut{color:var(--mut)} code{font-size:12px}
button,input[type=submit]{background:var(--acc);color:#fff;border:0;border-radius:6px;padding:6px 12px;cursor:pointer;margin:2px}
input,select,textarea{font:inherit;padding:4px;border:1px solid var(--line);border-radius:4px;background:var(--card);color:var(--fg)}
nav a{margin-right:14px} img.pv{max-width:240px;border:1px solid var(--line);margin:4px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(300px,1fr));gap:10px}
@media(max-width:600px){table{display:block;overflow-x:auto}}
"""
JOBS: dict[str, dict] = {}


def serve(cfg, profile: str, port: int):
    import uvicorn

    app = build_app(profile)
    print(f"rm-daily dashboard ({profile}): http://127.0.0.1:{port}/")
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")


def build_app(profile: str) -> FastAPI:
    app = FastAPI()

    def cfg():
        return load_config(default_config_path(profile))

    def con():
        from ..pipeline import open_db

        return open_db(cfg())

    def page(title, body):
        nav = "<nav><a href='/'>Status</a><a href='/settings'>Settings</a><a href='/review'>Review</a><a href='/runs'>Runs</a></nav>"
        return HTMLResponse(f"<!doctype html><html><head><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
                            f"<title>rm-daily</title><style>{CSS}</style></head><body>{nav}<h1>{html.escape(title)}</h1>"
                            f"<p class=mut>profile <b>{profile}</b> · workspace <code>{cfg().workspace_id}</code></p>{body}</body></html>")

    def check(tok):
        if tok != TOKEN:
            raise HTTPException(403, "bad form token")

    def form(action, inner, label="Go"):
        return f"<form method=post action='{action}' style='display:inline'><input type=hidden name=tok value='{TOKEN}'>{inner}<input type=submit value='{html.escape(label)}'></form>"

    @app.get("/", response_class=HTMLResponse)
    def index():
        c, h = cfg(), scheduler.health(cfg(), profile)
        db = con()
        w = "".join(f"<li class=warn>{html.escape(x)}</li>" for x in h["warnings"]) or "<li>none</li>"
        jobs = "".join(f"<li>{html.escape(k)}: {html.escape(v['status'])} {html.escape(str(v.get('result', ''))[:300])}</li>" for k, v in list(JOBS.items())[-5:])
        nxt = "".join(f"<tr><td>{x['type']}</td><td>{x['generation_starts']}</td><td>{x['ready_target']}</td><td class=mut>{html.escape(x['where'])}</td></tr>" for x in h["next_runs"])
        srcs = "".join(f"<tr><td>{r['source_id']}</td><td>{r['status']}</td><td>{r['record_count']}</td><td>{r['as_of'][:16]}</td><td class=mut>{html.escape(r['detail'] or '')}</td></tr>"
                       for r in db.execute("SELECT * FROM source_fetch WHERE workspace_id=? AND id IN (SELECT id FROM source_fetch GROUP BY source_id HAVING fetched_at=MAX(fetched_at))", (c.workspace_id,)))
        arts = ""
        for a in db.execute("SELECT * FROM artifact WHERE workspace_id=? ORDER BY local_date DESC, created_at DESC LIMIT 15", (c.workspace_id,)):
            pv = Path(a["pdf_path"]).parent / "previews" / f"{Path(a['pdf_path']).stem}.p1.png"
            arts += (f"<tr><td><a href='/artifact/{a['id']}'>{a['local_date']} {a['type']} r{a['revision']}</a></td><td>{a['state']}</td>"
                     f"<td><code>{html.escape(a['rm_doc_id'] or '—')}</code><br><span class=mut>/{html.escape(a['rm_folder'] or '')}/{html.escape(a['rm_visible_name'] or '')}</span></td>"
                     f"<td>{'✓ ' + a['device_confirmed_at'][:16] if a['device_confirmed_at'] else form('/confirm/' + a['id'], '', 'Seen on tablet') if a['state'] == 'published' else ''}</td>"
                     f"<td>{'<img class=pv style=max-width:90px src=/file?p=' + str(pv) + '>' if pv.exists() else ''}</td></tr>")
        run_now = form("/run", "<select name=types><option value='briefing,morning'>briefing + morning</option><option value=evening>evening</option>"
                       "<option value=briefing>briefing</option><option value=morning>morning</option></select> <label><input type=checkbox name=publish value=1 checked> publish</label>"
                       " <label><input type=checkbox name=regenerate value=1> new revision</label>", "Generate now")
        body = (f"<div class=grid><div class=card><b>Warnings</b><ul>{w}</ul></div>"
                f"<div class=card><b>Claude login</b> {html.escape(str(h['claude_auth'].get('loginExpiresAt')))} ({h['claude_auth'].get('days_left')} days)<br>"
                f"<b>reMarkable</b> {'paired' if h['remarkable_paired'] else '<span class=warn>not paired</span>'}<br>"
                f"<b>Scheduler</b> {'loaded' if h['launchd']['loaded'] else 'not installed'} · {'<span class=warn>paused</span>' if c.schedule.paused else 'active'} · host tz {h['host_timezone']}<br>"
                f"<b>Last OK</b> generate {h['last_ok']['generate'] or '—'} · ingest {h['last_ok']['ingest'] or '—'}<br><b>Needs review</b> <a href=/review>{h['needs_review']}</a></div></div>"
                f"<div class=card>{run_now} {form('/ingest', '', 'Pull handwriting now')} "
                f"{form('/pause', '', 'Resume' if c.schedule.paused else 'Pause')}<ul class=mut>{jobs}</ul></div>"
                f"<h2>Next scheduled runs</h2><table><tr><th>artifact</th><th>generation starts</th><th>ready target</th><th>where</th></tr>{nxt}</table>"
                f"<h2>Source coverage (latest)</h2><table><tr><th>source</th><th>status</th><th>records</th><th>as of</th><th>detail</th></tr>{srcs}</table>"
                f"<h2>Documents</h2><table><tr><th>document</th><th>state</th><th>tablet id / path</th><th>device</th><th></th></tr>{arts}</table>")
        return page("Daily pilot", body)

    def _bg(name, fn):
        JOBS[name] = {"status": "running", "at": datetime.now().isoformat(timespec="seconds")}

        def run():
            try:
                JOBS[name].update(status="done", result=fn())
            except Exception as e:  # noqa: BLE001
                JOBS[name].update(status="failed", result=f"{type(e).__name__}: {e}")

        threading.Thread(target=run, daemon=True).start()

    @app.post("/run")
    def run_now(tok: str = Form(...), types: str = Form(...), publish: str = Form(None), regenerate: str = Form(None)):
        check(tok)
        from ..pipeline import generate

        c = cfg()
        d = datetime.now(scheduler.effective_tz(c)).date()
        _bg(f"generate {types} {datetime.now():%H:%M:%S}", lambda: [(a["type"], a.get("state")) for a in
                                                                    generate(c, profile, types.split(","), d, publish=bool(publish), regenerate=bool(regenerate), trigger="dashboard")["artifacts"]])
        return RedirectResponse("/", 303)

    @app.post("/ingest")
    def ingest_now(tok: str = Form(...)):
        check(tok)
        from ..ingest import ingest

        _bg(f"ingest {datetime.now():%H:%M:%S}", lambda: {k: v for k, v in ingest(cfg(), profile, force=True).items() if k in ("new_revisions", "errors")})
        return RedirectResponse("/", 303)

    @app.post("/pause")
    def pause(tok: str = Form(...)):
        check(tok)
        (scheduler.cmd_resume if cfg().schedule.paused else scheduler.cmd_pause)(cfg(), profile)
        return RedirectResponse("/", 303)

    @app.post("/confirm/{aid}")
    def confirm(aid: str, tok: str = Form(...)):
        check(tok)
        from .. import db as dbm

        dbm.update(con(), "artifact", "id", aid, {"device_confirmed_at": dbm.now_utc()})
        return RedirectResponse("/", 303)

    @app.get("/file")
    def file(p: str):
        c = cfg()
        rp = Path(p).resolve()
        if not any(rp.is_relative_to(x.resolve()) for x in (c.project_root, c.state_dir / "raw")) or rp.suffix not in (".png", ".pdf", ".json"):
            raise HTTPException(404)
        return FileResponse(rp)

    @app.get("/artifact/{aid}", response_class=HTMLResponse)
    def artifact(aid: str):
        a = con().execute("SELECT * FROM artifact WHERE id=?", (aid,)).fetchone()
        if not a:
            raise HTTPException(404)
        pdir = Path(a["pdf_path"]).parent / "previews"
        imgs = "".join(f"<a href='/file?p={p}'><img class=pv src='/file?p={p}'></a>" for p in sorted(pdir.glob(f"{Path(a['pdf_path']).stem}.p*.png")))
        hw = "".join(f"<a href='/file?p={r['image_path']}'><img class=pv src='/file?p={r['image_path']}'></a><br><span class=mut>{r['page_key']} ink {r['ink_hash'][:8]} · {r['state']} · cloud {r['cloud_modified_at']}</span><br>"
                     for r in con().execute("SELECT * FROM page_revision WHERE artifact_id=? AND image_path IS NOT NULL ORDER BY first_seen_at DESC", (aid,)))
        plan = json.loads(a["plan_json"] or "{}")
        mods = "".join(f"<tr><td>{m['module']}</td><td><code>{m['prompt_id'] or ''}</code></td><td>{m['priority']}</td><td>{html.escape(m['reason'])}</td><td class=mut>{html.escape(json.dumps(m['evidence'])[:200])}</td></tr>" for m in plan.get("modules", []))
        snap = json.loads(a["source_snapshot_json"] or "{}")
        cov = "".join(f"<tr><td>{k}</td><td>{v['status']}</td><td class=mut>{html.escape(json.dumps(v.get('coverage'))[:400])}</td></tr>" for k, v in snap.items())
        return page(f"{a['local_date']} {a['type']} r{a['revision']}",
                    f"<p>State {a['state']} · tablet <code>{a['rm_doc_id']}</code> · <a href='/file?p={a['pdf_path']}'>PDF</a> · <a href='/file?p={a['manifest_path']}'>manifest</a></p>"
                    f"<h2>Preview</h2>{imgs}<h2>Handwriting pulled</h2>{hw or '<p class=mut>none yet</p>'}"
                    f"<h2>Why each module is here</h2><table><tr><th>module</th><th>prompt</th><th>prio</th><th>reason</th><th>evidence</th></tr>{mods}</table>"
                    f"<h2>Sources used</h2><table>{cov}</table><p class=mut>flags {html.escape(json.dumps(plan.get('flags')))} · dropped {html.escape(json.dumps(plan.get('dropped')))}</p>")

    @app.get("/review", response_class=HTMLResponse)
    def review():
        from .. import store

        c = cfg()
        rows = [o for o in store.effective_observations(con(), c.workspace_id) if o.get("needs_review") or o["state"] in ("unreadable", "unknown")]
        out = ""
        for o in rows[-40:]:
            pr = con().execute("SELECT image_path FROM page_revision WHERE id=?", (o["page_revision_id"],)).fetchone()
            out += (f"<div class=card><b>{o['local_date']} · {o['prompt_id']}</b> <span class=warn>{html.escape(o.get('review_reason') or o['state'])}</span><br>"
                    f"{'<a href=/file?p=' + pr['image_path'] + '>annotated page</a>' if pr and pr['image_path'] else ''}<br>"
                    + form(f"/correct/{o['id']}", f"<select name=state>{''.join(f'<option {chr(32) + chr(115) + chr(101) + chr(108) + chr(101) + chr(99) + chr(116) + chr(101) + chr(100) if s == o['state'] else chr(32)}>{s}</option>' for s in ('answered', 'blank', 'erased', 'checked', 'unchecked', 'unreadable'))}</select>"
                           f"<br><textarea name=text rows=3 style='width:100%'>{html.escape(o.get('transcription') or '')}</textarea><input name=value placeholder='value JSON (optional)' value='{html.escape(o.get('value_json') or '')}'>", "Save correction")
                    + "</div>")
        return page("Review handwriting", out or "<p>Nothing needs review.</p>")

    @app.post("/correct/{oid}")
    def correct(oid: str, tok: str = Form(...), state: str = Form(...), text: str = Form(""), value: str = Form("")):
        check(tok)
        from ..ingest import apply_correction

        v = json.loads(value) if value.strip() else None
        apply_correction(cfg(), oid, state, text, v, note="dashboard")
        return RedirectResponse("/review", 303)

    @app.get("/runs", response_class=HTMLResponse)
    def runs():
        rows = "".join(f"<tr><td>{r['started_at'][:19]}</td><td>{r['kind']}</td><td>{r['status']}</td><td>{r['trigger'] or ''}</td><td class=mut>{html.escape((r['error'] or '')[:200])}</td></tr>"
                       for r in con().execute("SELECT * FROM run WHERE workspace_id=? ORDER BY started_at DESC LIMIT 60", (cfg().workspace_id,)))
        return page("Runs", f"<table><tr><th>started (UTC)</th><th>kind</th><th>status</th><th>trigger</th><th>error</th></tr>{rows}</table>")

    @app.get("/settings", response_class=HTMLResponse)
    def settings():
        c = cfg()
        rows = ""
        for t in ARTIFACT_TYPES:
            a = c.artifacts[t]
            mods = " ".join(f"<label><input type=checkbox name='{t}.mod.{m}' value=1 {'checked' if on else ''}>{m}</label>" for m, on in a.modules.items())
            srcs = " ".join(f"<label><input type=checkbox name='{t}.src.{s.id}' value=1 {'checked' if s.id in a.sources else ''}>{s.id}</label>" for s in c.sources)
            rows += (f"<div class=card><b>{t}</b> <label><input type=checkbox name='{t}.enabled' value=1 {'checked' if a.enabled else ''}> enabled</label> · ready at "
                     f"<input name='{t}.ready_at' value='{a.ready_at:%H:%M}' size=5> · page limit <input name='{t}.page_limit' value='{a.page_limit}' size=2><br>"
                     f"<span class=mut>modules</span> {mods}<br><span class=mut>sources</span> {srcs}</div>")
        src = "".join(f"<tr><td><label><input type=checkbox name='source.{s.id}.enabled' value=1 {'checked' if s.enabled else ''}> {s.id}</label></td><td>{s.provider} via {s.route}</td>"
                      f"<td>{html.escape(s.account_label)}</td><td>lookback <input name='source.{s.id}.lookback' value='{s.lookback_hours}' size=3> h</td></tr>" for s in c.sources)
        body = form("/settings", f"<div class=card>Timezone <input name=timezone value='{c.timezone}'> <label><input type=checkbox name=follow_host_timezone value=1 {'checked' if c.follow_host_timezone else ''}> follow this Mac's timezone when travelling</label><br>"
                    f"Project root <input name=project_root value='{c.project_root}' size=50><br>reMarkable folder <input name=remarkable_folder value='{c.remarkable_folder}'><br>"
                    f"Interests <input name=interests value='{html.escape(', '.join(c.interests))}' size=50><br>Standing priorities <input name=priorities value='{html.escape(', '.join(c.priorities))}' size=50><br>"
                    f"Tone <input name=tone value='{html.escape(c.tone)}' size=60><br>Layout <select name=direction><option {'selected' if c.layout.direction == 'ledger' else ''}>ledger</option><option {'selected' if c.layout.direction == 'margin' else ''}>margin</option></select></div>"
                    f"<h2>Sources</h2><table>{src}</table><h2>Artifacts</h2>{rows}", "Save settings")
        return page("Settings", body + "<p class=mut>Saved settings are validated against the schema before they replace config/workspace*.yaml.</p>")

    @app.post("/settings")
    async def save(request: Request):
        f = await request.form()
        check(f.get("tok"))
        path = default_config_path(profile)
        c = load_config(path)
        d = c.model_dump(mode="json")
        d.update(timezone=f["timezone"], follow_host_timezone=bool(f.get("follow_host_timezone")), project_root=f["project_root"],
                 remarkable_folder=f["remarkable_folder"], tone=f["tone"],
                 interests=[x.strip() for x in f["interests"].split(",") if x.strip()], priorities=[x.strip() for x in f["priorities"].split(",") if x.strip()])
        d["layout"]["direction"] = f["direction"]
        for s in d["sources"]:
            s["enabled"] = bool(f.get(f"source.{s['id']}.enabled"))
            s["lookback_hours"] = int(f.get(f"source.{s['id']}.lookback") or s["lookback_hours"])
        for t in ARTIFACT_TYPES:
            a = d["artifacts"][t]
            a["enabled"] = bool(f.get(f"{t}.enabled"))
            a["ready_at"] = f[f"{t}.ready_at"]
            a["page_limit"] = int(f[f"{t}.page_limit"])
            a["modules"] = {m: bool(f.get(f"{t}.mod.{m}")) for m in a["modules"]}
            a["sources"] = [s["id"] for s in d["sources"] if f.get(f"{t}.src.{s['id']}")]
        from ..config import WorkspaceConfig

        try:
            save_config(WorkspaceConfig.model_validate(d), path)
        except Exception as e:  # noqa: BLE001
            return page("Settings not saved", f"<p class=warn>{html.escape(str(e))}</p><a href=/settings>back</a>")
        return RedirectResponse("/settings", 303)

    return app
