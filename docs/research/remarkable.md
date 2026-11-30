# reMarkable cloud: feasibility research for the daily-briefing pilot

Accessed 2026-11-28. Target: reMarkable Paper Pro (11.8", color), cloud only, macOS arm64.
Nothing was paired, no credentials were used, and no cloned code or downloaded binary was run.

Legend: **[code]** = verified by reading source at the commit listed. **[docs]** = read in a README, issue, or official page. **[inference]** = my conclusion, not yet tested.

## Recommendation

Use **ddvk/rmapi v0.0.35 (release binary)** for the cloud work, and **rmscene 0.8.0 + PyMuPDF** in our own Python code for parsing and rendering.

| Step | Tool |
|---|---|
| Pair, mkdir, put, ls/find, stat, get (raw `.rmdoc` zip) | `rmapi` binary, called from Python with `subprocess` |
| Parse `.content` / cPages, detect per-page changes | Our Python code (JSON + SHA-256 of each `.rm` file) |
| Render ink over the PDF page to PNG | Our Python code: rmscene 0.8.0 + PyMuPDF, modelled on `wavyrai/rm-mcp` `rm_mcp/extract/render.py` (MIT) |

Do **not** use:
- **`rmapi geta`** for rendering. Its v6 parser reads only line and glyph blocks, and its stroke colors are a fixed 5-color switch (black/white/grey/blue/red). Paper Pro colors other than those come out uncolored. **[code]** `encoding/rm/v6.go`, `annotations/pdf.go:189-200`.
- **`rmc`** from PyPI. 0.3.0 pins `rmscene<0.7`, its PDF export shells out to Inkscape, it draws ink only (no PDF background), it hard-codes the rM2 1404x1872 frame, and Paper Pro misalignment (rmc #31) is still open. **[code]**
- **rm-mcp 2.0.0 as the cloud client for now.** It is the cleanest pure-Python sync client, but it fails on accounts whose root index is still schema 3 (open issues #21, #23, last updated 2026-11-26). **[docs]** The cause is confirmed in code: `_get_file` requires `sha256(blob) == hash`, which holds only for schema 4. **[code]**

### Install steps

```bash
# 1. rmapi binary (no Go needed). The checksum below matches GitHub's asset digest.
mkdir -p tools/rmapi && cd tools/rmapi
curl -fsSLO https://github.com/ddvk/rmapi/releases/download/v0.0.35/rmapi-macos-arm64.zip
echo "fb55b6c782b83dc0ccbb236359d738727c4c600378feae920fcab505862f624a  rmapi-macos-arm64.zip" | shasum -a 256 -c
unzip -o rmapi-macos-arm64.zip     # -> ./rmapi (Mach-O arm64, ad-hoc signed)
# The digest can be re-checked with:
#   gh release view v0.0.35 -R ddvk/rmapi --json assets -q '.assets[]|"\(.name) \(.digest)"'
# Keep its config out of $HOME: RMAPI_CONFIG=<project>/.state/rmapi.conf (or keep the token in the Keychain and write the file only at run time).

# 2. Python deps
uv add "rmscene==0.8.0" "pymupdf>=1.24"
```

Verified: I downloaded the zip and its SHA-256 matched GitHub's digest. `file` reports Mach-O arm64, and `codesign` reports an ad-hoc, linker-signed binary. Because curl doesn't add the quarantine attribute, Gatekeeper should not block it. **[inference]** I did not execute the binary.

Pairing (manual, one time): `RMAPI_CONFIG=… ./rmapi` prompts for the code from `https://my.remarkable.com/device/browser/connect`. rmapi master fixed the URL shown in that prompt after v0.0.35 (commit d291881). The code itself is the same. **[code]**

## Versions inspected

| Project | Version / commit | Date | Language |
|---|---|---|---|
| [ddvk/rmapi](https://github.com/ddvk/rmapi) | release v0.0.35; master `aa60dac` (2 commits ahead: auth URL text, PR #74) | release 2026-08-19; master 2026-08-23 | Go |
| [ricklupton/rmscene](https://github.com/ricklupton/rmscene) | PyPI 0.8.0; `d7d86ca` | 2026-04-05 | Python |
| [ricklupton/rmc](https://github.com/ricklupton/rmc) | PyPI 0.3.0 (2025-03-21); master `d140843` = 0.3.1-dev, needs rmscene 0.8 | master 2026-11-22 | Python |
| [wavyrai/rm-mcp](https://github.com/wavyrai/rm-mcp) | PyPI 2.0.0; `9eeb847` | 2026-11-10 | Python |
| [SamMorrowDrums/remarkable-mcp](https://github.com/SamMorrowDrums/remarkable-mcp) | PyPI 2.1.0 (2026-08-17); `5b8fa7f` | 2026-11-11 | Python |
| [gabrielanhaia/remarkable-brain](https://github.com/gabrielanhaia/remarkable-brain) | `2565d91` | 2026-07-11 | TypeScript |
| [bekk/remarkable-claude-skill](https://github.com/bekk/remarkable-claude-skill) | `01515b9` (single commit) | 2026-04-23 | Python |
| [MilkyEngineer/scriptorium](https://github.com/MilkyEngineer/scriptorium) | 0.1.0; `81b1eb8` | 2026-10-19 | Python |
| [mdesenfants/reorgable](https://github.com/mdesenfants/reorgable) | `640aafa` | 2026-03-20 | TypeScript (Cloudflare Workers) |

## Capability matrix

A = available in code (not tested live) · T = tested live · U = uncertain · C = needs custom work · — = not implemented. No live test was possible without pairing, so nothing is marked T.

| Operation | rmapi 0.0.35 | rm-mcp 2.0.0 | remarkable-mcp 2.1.0 | rmscene 0.8 + PyMuPDF (ours) | rmc |
|---|---|---|---|---|---|
| 1. Pair with one-time code, store token | A (`~/.rmapi` or `RMAPI_CONFIG`) | A (`register_device`, token file 0600) | A | — | — |
| 2a. Create folder | A (`mkdir`, one level per call, no `-p`) | A (folders created by `send`) | A (`create_folder`) | — | — |
| 2b. Upload PDF into folder with chosen name | A (`put file.pdf /Daily/2026-11`; the visible name is the local file's name, so copy or rename first) | A (`send(source, folder, title)`) | A (`upload_document(content, name, "pdf", parent_id)`) | — | — |
| 3a. List with stable IDs | A (`ls --json` / `find --compact`: id, parent, version, modifiedClient) | A | A | — | — |
| 3b. Detect change per document | U/C: `modifiedClient` and `version` from `ls --json`; the doc hash is not in the CLI JSON | A (root `generation`, per-doc index hash) | A | — | — |
| 3c. Detect change per page | C: hash each `<page>.rm` in the downloaded zip | A (per-file blob hashes in the doc index; `page_content_hashes`) | A | C (simple) | — |
| 4. Download raw `.content` / `.metadata` / `.rm` | A (`get` writes a plain zip of every blob as `<name>.rmdoc`; `get --id`) | A (`download` → zip) | A | — | — |
| 5. Render ink over the PDF page (PNG) | U: `geta` gives a PDF with limited colors | A (PyMuPDF: `show_pdf_page` + ink, uses `color_rgba`) | A (known color/width bugs #212, #189) | C (~200 lines, port of rm-mcp render.py) | ink-only SVG; PDF via Inkscape |
| 5b. Paper Pro colors / highlighter | weak (fixed palette for strokes; highlights use RGBA since PR #59) | A | U | A (rmscene stores `color_rgba` on lines and highlights) | A on master (palette + `color_rgba`) |
| 6. Stable page IDs (cPages) | n/a (raw files) | A, but uses list order, not `idx` | A | C (sort by `idx.value`) | — |
| Schema 3 + 4 accounts | A (`api/sync15/tree.go` handles both) | **broken on schema 3** (#21/#23) | A (`_hash_entries` for v3; writes v4) | n/a | n/a |

## Findings per candidate

### ddvk/rmapi (Go)
- **Maintained:** about 1 release a month in 2026 (0.0.33 on 04-30, 0.0.34 on 05-22, 0.0.35 on 08-19). The binaries attached to 0.0.35 include `rmapi-macos-arm64.zip`. **[docs]**
- **Sync protocol:** schema 3 and schema 4 indexes are handled (`SchemaVersionV3`/`V4` in `api/sync15/tree.go`). 0.0.35 includes the root-index sort fix (#77) behind the "400 after 3 months" error (#78). **[code]**
- **`put`:** `put [--force|--content-only] [--coverpage 0|1] [--currentpage N] [--contrast …] <local> [remote_dir]`. The visible name comes from `util.DocPathToName(localPath)`, so the local filename sets the name. **[code]** `shell/put.go`
- **`mkdir`:** creates a single level, errors "directory doesn't exist" if the parent is missing, and prints "entry already exists" when the folder exists, so it is safe to call idempotently. **[code]** `shell/mkdir.go`
- **`get`:** `FetchDocument` zips every blob listed in the doc index (`.content`, `.metadata`, `.pagedata`, `.pdf`, `<page>.rm`) into `<name>.rmdoc`. `get --id <uuid>` avoids path lookups. **[code]** `api/sync15/apictx.go:81`
- **`geta`:** parses v6 with a minimal reader (block types 0x03 glyph and 0x05 line only, `encoding/rm/v6.go`). Strokes are colored by a 5-case switch, and v6 highlights use RGBA (PR #59, 2026-06). Not suitable for Paper Pro color ink. **[code]**
- **Open risk, issue #60** (updated 2026-10-13): on a Paper Pro, `geta/get/mget` fail with "file doesn't exist" or "archive does not contain a unique pagedata file". The pagedata error comes from `archive/reader.go:152`, which is used by the `geta` path. `get` (`FetchDocument`) does not read pagedata, so the "file doesn't exist" part is probably a path problem that `get --id` avoids. **[code + inference]**
- Issue #66 tracks possible upcoming API changes (e.g. `tectonic` hosts). This is speculative. **[docs]**

### rmscene 0.8.0 (Python)
- v6 parser with new blocks `0x0D` SceneInfo (incl. `paper_size`) and `0x08` tombstone, Paper Pro pen colors (`GREEN_2`, `CYAN`, `MAGENTA`, `YELLOW_2`, `HIGHLIGHT=9` with the real color in `color_rgba`), and highlighter color stored on `GlyphRange` (0.8.0). Unknown or failed blocks become `UnreadableBlock`, so parsing continues. **[code + changelog]**
- Open issue #63: rmscene pins `packaging>=23,<24`, which conflicts in uv with anything requiring `packaging>=24`. Workaround: `[tool.uv] override-dependencies = ["packaging>=24"]` (the issue reporter says 0.8.0 works with packaging 26.3). **[docs]**

### rmc
- PyPI 0.3.0 requires `rmscene<0.7`, which is incompatible with 0.8. Master (0.3.1-dev, 2026-11-22) requires `rmscene>=0.8,<0.9` and adds highlighter colors (2026-04). **[code]**
- `exporters/pdf.py` calls `inkscape`. `exporters/svg.py` hard-codes `SCREEN_WIDTH=1404, SCREEN_HEIGHT=1872, DPI=226` and draws no PDF background. **[code]** Issue #31 "Rendered PDFs from Paper Pro misaligned" is open. Issue #43 notes that templates aren't supported. **[docs]**

### wavyrai/rm-mcp 2.0.0 (Python, MIT) — best code to learn from
- Has its own sync client (`rm_mcp/clients/cloud.py`): auth via `webapp-prod.cloud.remarkable.engineering/token/json/2/{device,user}/new`, reads `internal.cloud.remarkable.com/sync/v4/root`, blobs at `/sync/v3/files/<sha256>` with the required `rm-filename` header, uploads with a CRC32C `x-goog-hash`, and commits the root with an optimistic `generation` check (409/412 → `RootConflict`). **[code]**
- Upload is implemented: `writes.send(source, folder, title)` creates missing folders and the document in one root commit, and never deletes. **[code]**
- Rendering (`extract/render.py`) uses rmscene + PyMuPDF only, with no Cairo or Inkscape. An annotated PDF page is drawn at its physical size with 226/72 units per point, x centred on 0, and ink on top. Colors come from `color_rgba` first, then a palette. This is the model for our renderer. **[code]**
- Blockers: schema-3 accounts can't load at all (#21/#23). Page order follows the cPages list order, not `idx.value`. The cache and token live under its own app paths. It is packaged as an MCP server, not a library. **[code + docs]**

### SamMorrowDrums/remarkable-mcp 2.1.0 (Python)
- Cloud client in `remarkable_mcp/sync.py`: reads schema 3 (rmapi-style `HashEntries`) and schema 4, and always writes the root as schema 4 ("current servers reject new schema-3 root uploads"). It includes `create_folder`, `upload_document(content, name, "pdf", parent_id)`, `rename`, `move`, and retry/backoff on root conflicts. **[code]**
- Paper Pro: has a points-per-unit table keyed by `paper_size`, with `(1620, 2160): 0.3144` labelled "best-effort calibration". **[code]**
- Open rendering bugs: #212 (highlighter, shader and text-highlight colors all render #FFD700, and every stroke is 5.0 wide) and #189 (stroke width saturates). The project is large (16k lines, SSH/USB modes, Tesseract). **[docs]**
- This is the best fallback if we later want pure Python with no Go binary. We would vendor `sync.py` (license: MIT) rather than depend on the server package. **[inference]**

### gabrielanhaia/remarkable-brain (TypeScript)
- Read-only. It shells out to the `rmapi` binary (`-ni refresh`, `find --compact /`, `stat`, `get`) and renders with `rmc -t svg` + `rsvg-convert`. README: "it never uploads or modifies anything." **[code + docs]**

### bekk/remarkable-claude-skill (Python)
- Wraps the `rmapi` binary for `ls`, `mkdir`, `put`, `get`, and `find`. Renders ink onto the PDF with rmscene + PyMuPDF (`renderer.py`), but uses `tree.walk()` with a fixed 1872 reference scale, a basic palette, and no group transforms. One commit, April 2026. **[code]**

### MilkyEngineer/scriptorium 0.1.0 (Python, Docker)
- Has its own httpx cloud client (`cloud/client.py`), but it is **read-only**: the README says "push and restore are still to come". Push tools exist only in the plan and README. **[code + docs]**
- Its geometry notes measured on a Paper Pro **Move** (`library/render.py` docstring): annotated PDF pages use 226/72 units per point with the top-centre at the origin, and "the `.rm` of such a page reports the legacy 1404 x 1872 paper size, which is ignored". Its page ordering sorts cPages by `idx.value`, with ties broken by position (`library/pages.py`). **[code]**
- It renders using a pinned fork of `remarkable_mcp.extract` + pypdfium2. **[code]**

### mdesenfants/reorgable (TypeScript)
- Closest to our use case: a daily briefing PDF uploaded each morning. Upload only. It uses the web-import endpoint `POST internal.cloud.remarkable.com/doc/v2/files` with an `rm-meta` header carrying base64 `{"file_name": …}`. That endpoint has **no folder support**: `toUploadName` returns `"<folder> - <file>"` in the root. There is no download or render. **[code]**

## cPages and stable page IDs (operation 6)
- `.content` → `cPages.pages[]` entries carry `id` (a UUID that names `<docid>/<id>.rm`), `idx.value` (a fractional-index sort string), an optional `redir.value` (the 0-based source PDF page; absent for inserted blank pages), and `deleted.value` for pages removed on the tablet. **[code: rm-mcp `extract/pages.py`, scriptorium `library/pages.py` + tests]**
- To get stable IDs across insert and reorder: key on `id`, order by `idx.value` (ties broken by list position), skip deleted pages, and map to the PDF page through `redir`. A page with no `.rm` has no ink. **[inference, consistent with scriptorium tests]** Verify with one real annotated fixture after pairing.

## Paper Pro display and PDF page size
Official spec page ([remarkable.com Paper Pro features](https://remarkable.com/products/remarkable-paper/pro/details/features), accessed 2026-11-28): **11.8", 2160 x 1620 px, 229 PPI, 4:3, Canvas Color (E Ink Gallery 3)**. Device: 274.1 x 196.6 x 5.1 mm, about 525 g. **[docs]**
- Active area: 1620/229 by 2160/229 = **7.07 x 9.43 in = 509 x 679 pt (179.7 x 239.6 mm)**, portrait. **[calculation]**
- Recommended page: **509 x 679 pt** (or any 3:4 page, e.g. 6 x 8 in = 432 x 576 pt). A 3:4 page fills the screen without letterboxing. Letter and A4 (about 1:1.29 and 1:1.41) leave bars. **[inference]**
- Toolbar: the pen toolbar overlays the left edge and can be collapsed. reMarkable publishes no margin guidance that I could find. Leave about 0.4 in (30 pt) clear on the left, and keep writing space away from the top-left menu button. **[inference]**
- Ink coordinates: about 226 units/inch on all models. On a PDF page, ink x is centred on the page and y runs from the top, and the scene's `paper_size` may still say 1404x1872. Render at PDF size × 226/72 and ignore `paper_size` for PDF pages. **[code: rm-mcp, scriptorium]**

## Firmware
The [release notes overview](https://support.remarkable.com/articles/Knowledge/Release-notes-overview) (accessed 2026-11-28) lists **3.29 (October 2026)** as the latest, after 3.28 (September 2026) and 3.27 (May 2026). None of these mention sync or file-format changes. **[docs]**

## Subscription (Connect) and sync limits
[Using reMarkable without a subscription](https://support.remarkable.com/articles/Knowledge/Using-reMarkable-without-a-subscription) (published 2026-11-25): "cloud sync is limited without a subscription". "Only files used and synced online within the last 50 days continue to be stored in the reMarkable cloud." Files left unopened stop receiving cloud updates, and changes to them stay on the tablet. **[docs]**
- Implication for us: a daily document is opened and annotated within days, so it stays inside the 50-day window. Old briefings will drop off the cloud, which is fine if we archive locally after each pull. The API operations themselves are not gated by Connect in any of the code I read. **[inference]** Connect is still worth it as a safety margin. See also [About Connect Subscription](https://support.remarkable.com/articles/Knowledge/About-Connect-Subscription) and [pricing](https://remarkable.com/shop/connect/pricing). Search results disagree on trial length and price, so check my.remarkable.com.

## Top risks
1. **Unofficial API.** rmapi has needed fixes in 2026 (#78 root sort, `rm-filename` header changes noted by rm-mcp). Mitigation: pin the binary version, keep a raw-zip archive, and add a canary `ls`.
2. **Schema 3 vs 4.** Don't use rm-mcp 2.0.0's client until #21 is fixed. rmapi handles both.
3. **Rendering fidelity on Paper Pro.** Ours is custom code. Validate against a tablet-exported PDF of the same page (color pens, highlighter, inserted page, zoomed or scrolled page).
4. **rmapi Paper Pro issue #60.** Use `get --id`, never `geta`.
5. **Page ordering.** Sort by `idx.value`. rm-mcp's list-order approach may be wrong after reorders (unverified).
6. **rmscene `packaging<24` pin.** Use a uv override if it conflicts.
