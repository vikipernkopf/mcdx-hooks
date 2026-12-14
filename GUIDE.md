# Guide for Agents: Editing Mathcad Files

This repository is a fork of
[MCXD-Converter](https://github.com/LPuehringerStudent/MCXD-Converter) with
extra editing tools, Mathcad Prime integration and a Wine/Lutris workflow.
It reads and writes Mathcad Prime `.mcdx` worksheets as text/YAML and exposes
an MCP server (`mcdx-mcp`) that agents can use to inspect and modify them.

---

## 1. How editing works (read this first)

- **Everything is in memory per path.** `open_worksheet` opens a worksheet
  into the server's session cache; edits stay there until `save_worksheet`
  writes them to disk. Nothing changes on disk implicitly.
- **An unedited file is byte-identical on save.** Only edited regions/parts
  are rewritten; all other package entries pass through untouched.
- **Region ids are strings** (e.g. `"11"`). Mathcad Prime renumbers region ids
  in document order when it saves a file, so ids are only stable for one file
  version — re-list regions after reopening/reloading.
- **Body regions and page-part regions are separate.** `list_regions` shows
  body regions from `mathcad/worksheet.xml`. Page header/footer text lives in
  `mathcad/header.xml` / `mathcad/footer.xml` and is accessed with the
  header/footer tools.
- **Inline math** is a nested math region inside a text region (`parent_id`
  in `list_regions`). It can be edited with `edit_math`, but it cannot be
  deleted or moved on its own (delete/move the parent text region instead).
- **Math is written in text notation** (`notation_help` / section 5).
  `edit_math` and `add_math` validate it and fail cleanly with a `ToolError`
  if it doesn't parse; on failure the worksheet is unchanged. Use
  `check_math` first for tricky expressions.
- **Saving over an existing file needs `overwrite=true`** (including saving
  back onto the path that was opened). Saving to a new `out_path` does not.
- **Unsaved changes guard:** `reopen_worksheet` and `close_worksheet` refuse
  if the session has unsaved edits unless you pass `discard=true`.
- **Errors are returned as tool errors** with readable messages (bad math,
  unknown region id, existing output file, missing Prime, etc.).

---

## 2. Typical agent workflow

1. `open_worksheet(path)` — load the file (absolute path).
2. `list_regions(path)` — see all body regions, types and content.
3. `read_region(path, region_id)` — get full details/layout of one region.
4. For math edits:
   - `notation_help()` if unsure about syntax;
   - `check_math(math)` to validate/normalize an expression;
   - `edit_math(path, region_id, math)` or `add_math(path, math, after=...)`.
5. For text/header/footer:
   - `edit_text`, `add_text`, `move_region`, `delete_region`;
   - `read_header`/`set_header_text`/`add_header_text`/`delete_header_region`;
   - `read_footer`/`set_footer_text`/`add_footer_text`/`delete_footer_region`.
6. `verify_in_prime(path)` (optional; needs Mathcad Prime running) to check
   Prime opens the edited state and accepts every math region.
7. `save_worksheet(path, out_path=..., overwrite=...)` — commit to disk.
8. If the user has Mathcad Prime open on that file:
   `reload_in_prime(path)` so the GUI reloads from disk (refuses if the GUI
   has unsaved changes unless `force=true`).

To pick up manual edits made in Mathcad or another tool, call
`reopen_worksheet(path)` (or `reopen_worksheet(path, discard=true)` to throw
away unsaved session edits).

---

## 3. MCP server setup

The server speaks MCP over stdio. Entry point is `mcdx_mcp.py` / installed
command `mcdx-mcp`.

Dependencies: `lxml`, `PyYAML`, `mcp>=2.3`. Locally in this fork they can be
installed into `.pylibs` (gitignored):

```bash
python3 -m pip install --target .pylibs lxml pyyaml mcp pymupdf pytest
PYTHONPATH=.pylibs python3 mcdx_mcp.py            # run the server directly
```

Or install the package in a virtual environment:

```bash
python3 -m venv .venv && source .venv/bin/activate
pip install -e ".[mcp,dev]"
mcdx-mcp                                          # command on PATH
```

MCP client config example:

```json
{
  "mcpServers": {
    "mcdx": {
      "command": "/path/to/mcdx-hooks/.venv/bin/mcdx-mcp",
      "env": {
        "MCDX_WINE": "/path/to/wine",
        "WINEPREFIX": "/path/to/mathcad-prefix",
        "MCDX_PRIME_DIR": "C:\\PTC\\Mathcad12"
      }
    }
  }
}
```

(`MCDX_WINE`/`WINEPREFIX`/`MCDX_PRIME_DIR` are only needed for the
`*_in_prime` / export tools.)

---

## 4. All MCP tools

There are 28 tools.

### Worksheet / session management

| Tool | What it does |
|---|---|
| `open_worksheet(path)` | Open a `.mcdx` worksheet (absolute path). Returns `{path, regions, dirty}`. Opens from the session cache if already open. |
| `list_open_worksheets()` | List worksheets currently held in memory: `{worksheets: [{path, regions, dirty}]}`. |
| `reopen_worksheet(path, discard=False)` | Drop the cached session and reload from disk (picks up external edits). Refuses unsaved edits unless `discard=true`. |
| `save_worksheet(path, out_path=None, overwrite=False)` | Write the worksheet to `out_path` (default: back to `path`). Existing files need `overwrite=true`. Returns `{saved_to}`. |
| `close_worksheet(path, discard=False)` | Forget the open session. Refuses if dirty unless `discard=true`. |

### Reading regions

| Tool | What it does |
|---|---|
| `list_regions(path)` | All body regions in document order: `{regions: [{id, type, parent_id, content}]}`. `type` is `math`, `text`, `plot` or `unknown`; `parent_id` is set for inline math inside a text region. |
| `read_region(path, region_id)` | All fields of one region, including layout attributes (`top`, `left`, `actualWidth`, `actualHeight`, …) and math/text specifics. |

### Editing math and body text

| Tool | What it does |
|---|---|
| `check_math(math)` | Validate an expression in text notation without touching a file. Returns `{ok, error, normalized}`. |
| `notation_help()` | The math text-notation table (see section 5). |
| `edit_math(path, region_id, math)` | Replace a math region's expression. Fails cleanly if it doesn't parse. |
| `edit_text(path, region_id, text)` | Replace a text region's plain text (keeps inline math and region styling). |
| `add_math(path, math, after=None)` | Add a math region below `after` (default: end). Returns `{region_id, region, dirty}`. |
| `add_text(path, text, after=None)` | Add a new body text region below `after` (default: end). Returns `{region_id, region, dirty}`. |
| `move_region(path, region_id, after=None, before=None, top=None, left=None)` | Move a top-level region in document order (`after` or `before` another region) and/or set its layout position (`top`/`left`, 1/96-inch units). Inline math can't be moved alone; a nested anchor resolves to its text region. |
| `delete_region(path, region_id)` | Delete a body region (a text region's inline math goes with it). Inline math can't be deleted alone. |

### Page header

| Tool | What it does |
|---|---|
| `read_header(path)` | Header text regions in document order: `{path, regions: [{region_id, text}], dirty}`. |
| `set_header_text(path, text, region_id=None)` | Replace a header region's text (default: first header text region). Keeps its font/layout attributes. |
| `add_header_text(path, text)` | Add a new header text region (works even when the header has no text region yet). Returns `{region_id, path, regions, dirty}`. |
| `delete_header_region(path, region_id)` | Delete a header text region, including its XAML package and relationship. |

### Page footer

| Tool | What it does |
|---|---|
| `read_footer(path)` | Footer text regions in document order (page-number fields are not text regions). |
| `set_footer_text(path, text, region_id=None)` | Replace a footer text region's text (default: first). |
| `add_footer_text(path, text)` | Add a new footer text region. Returns `{region_id, path, regions, dirty}`. |
| `delete_footer_region(path, region_id)` | Delete a footer text region, including its XAML package and relationship. |

### Mathcad Prime integration (Wine/Windows)

These require Mathcad Prime running and the environment variables
`MCDX_WINE`, `WINEPREFIX`, `MCDX_PRIME_DIR` (see section 6). They work on
the current MCP session state, including unsaved edits, unless noted.

| Tool | What it does |
|---|---|
| `verify_in_prime(path)` | Open a temporary copy of the current state in Prime, recalculate, save it and compare math regions. Returns `{loaded, error, seconds, regions_checked, changed_by_prime}`. Changes are `{region_id, kind: "math"\|"attributes", ours, prime}`. Does not write `path`. |
| `reload_in_prime(path, force=False)` | Reload an already-open worksheet from disk in the running Prime window (closes its open copy, reopens the file). Refuses if Prime reports unsaved changes unless `force=true` (which discards them). Returns `{reloaded, was_open, modified, error, seconds}`. |
| `recalculate_in_prime(path, out_path=None, overwrite=False)` | Open a copy in Prime and recalculate (`Synchronize`). With `out_path`, save Prime's recalculated `.mcdx` there (existing files need `overwrite=true`). Returns `{calculated, error, seconds, saved_to}`. |
| `export_pdf(path, out_path=None, overwrite=False)` | Recalculate in Prime, export XPS, convert to PDF with PyMuPDF. Default output: same name as the `.mcdx` with `.pdf`. Includes unsaved session edits. Requires PyMuPDF. |
| `export_xps(path, out_path=None, overwrite=False)` | Recalculate in Prime and export XPS directly. Default output: same name with `.xps`. Includes unsaved session edits. |

**Note on PDF export:** Mathcad's direct `SaveAs("*.pdf")` needs a Windows
PDF printer, which the Wine prefix does not have; the tool therefore exports
XPS and converts it to PDF on Linux (fixed layout preserved).

---

## 5. Math text notation

Used by `edit_math`, `add_math`, `check_math`, and shown by `notation_help`:

| Notation | Meaning |
|---|---|
| `x := expr` | Definition |
| `f(x, y) := expr` | Function definition |
| `H := [[a, b], [c, d]]` | Matrix (rows of columns) |
| `W[i] := expr` | Indexed variable definition |
| `expr =` / `x = 3` | Evaluation / equality |
| `expr -> result` | Symbolic evaluation |
| `expr \| solve x -> result` | Symbolic evaluation with keyword |
| `derivative(f(x), x)`, `derivative(f(x), x, 2)` | Derivatives |
| `integral(f(x), x, a, b)` | Definite integral |
| `limit(f(x), x, ∞)` | Limit |
| `sqrt(x)`, `nthroot(n, x)` | Roots |
| `+ - * / ^`, `>` | Operators |
| `π`, `e`, `∞` | Constants |

Additional notation from the converter docs:
- `2π`, `3x^2` — implicit multiplication (number followed by a term);
- `-1` — negative number literal; `-x` — negation; `neg(1)` — negation of a literal;
- `{a + b} / 2`, `e^{-x / 2}` — grouping implied by Prime (fraction/exponent);
- `(a + b) / 2` — explicit parentheses shown in Prime.

Unsupported constructs (programming blocks `if`/`for`/`while`, units, 3D
plots, embedded Excel) are **preserved verbatim** as long as you don't edit
them; replacing such a region with the text notation may lose features.
`check_math` returns the normalized form you'll get after saving.

---

## 6. Mathcad Prime configuration

`prime_check.py` drives a running Mathcad Prime via its COM automation API
through a small C# harness (`prime_harness/`, built automatically on first
use; requires the .NET 8 SDK on the host). Environment variables:

| Variable | Meaning | Default |
|---|---|---|
| `MCDX_WINE` | Wine binary that runs Prime | `/opt/wine-cachyos/bin/wine` |
| `WINEPREFIX` | Prime's Wine prefix | `~/.local/share/wineprefixes/mathcad` |
| `MCDX_PRIME_DIR` | Windows path of Prime's install dir | `C:\Program Files\PTC\Mathcad Prime 12.0.0.1` |

The harness build maps `MCDX_PRIME_DIR` into the prefix and rebuilds when
`prime_harness/Program.cs` or the `.csproj` changes. Prime must already be
running in GUI mode (automation attaches to the running window); `reload_in_prime`
also needs the same Wine prefix/server as the running Mathcad.

---

## 7. Python API

For scripts outside MCP:

```python
from mcdx_worksheet import Worksheet

ws = Worksheet.open("sheet.mcdx")
for r in ws.regions():                       # same fields as list_regions/worksheet.yaml
    print(r["region_id"], r["type"], r.get("math_string") or r.get("text"))

ws.set_math("11", "N := [[1], [2]]")         # RepackError if it doesn't parse
new_math = ws.add_math("z := N[1] * 2", after="11")
new_text = ws.add_text("Notes", after=new_math)
ws.set_text("0", "Results")
ws.move("0", after="11", top=120, left=30)
ws.delete("12")                              # inline math inside text can't be deleted alone

# header/footer
ws.header_regions()                          # [{'region_id': '2', 'text': '...'}, ...]
ws.set_header_text("Date: 2026-12-14")
rid = ws.add_header_text("Draft")
ws.footer_regions()
ws.set_footer_text("Confidential", region_id=...)
ws.delete_header_region(rid)

ws.save("sheet-edited.mcdx")                 # existing files need overwrite=True
```

Relevant methods: `open`, `regions`, `region`, `set_math`, `set_text`,
`add_math`, `add_text`, `move`, `delete`, `header_regions`, `set_header_text`,
`add_header_text`, `delete_header_region`, `footer_regions`, `set_footer_text`,
`add_footer_text`, `delete_footer_region`, `to_bytes`, `save`.

`RepackError` is raised for unparseable math; `KeyError` for unknown region
ids; `FileExistsError` for saving without `overwrite=True`.

---

## 8. CLI (`mcdx`)

`mcdx` and `python3 mcdx_converter.py` are the same command:

```bash
mcdx show input.mcdx                    # one line per region (math in text notation)
mcdx inspect input.mcdx [--json]        # regions + header/footer as text or full JSON dump
mcdx stats path/to/worksheets/          # notation coverage report (--json, --fail-on-gaps)
mcdx validate path/to/worksheets/ [--prime]   # validate worksheets; alias: check
mcdx unpack input.mcdx outdir/          # worksheet.yaml + assets/
mcdx repack outdir/ edited.mcdx         # --allow-fallback keeps original math on parse errors
mcdx convert [PATH...] [--out DIR] [--json]  # convert .mcdx to .xml/<name>/{worksheet.yaml, worksheet.xml, assets/, meta.json}
mcdx watch [PATH]                       # foreground watcher: convert saved .mcdx files (needs pyinotify)
mcdx diff a.mcdx b.mcdx                 # content diff ignoring layout and region ids (exit 0 same, 1 different)

# Editing (writes in place unless --out PATH is given)
mcdx set-math FILE REGION EXPR [--out PATH]
mcdx set-text FILE REGION TEXT [--out PATH]
mcdx add-math FILE EXPR [--after ID] [--out PATH]
mcdx move FILE REGION [--after ID | --before ID] [--top N] [--left N] [--out PATH]

# Mathcad Prime integration (needs MCDX_WINE / WINEPREFIX / MCDX_PRIME_DIR and Prime running)
mcdx export FILE [--pdf|--xps] [--out PATH] [--overwrite]
mcdx reload FILE [--force]
mcdx recalc FILE [--out PATH] [--overwrite]
mcdx batch-pdf [DIR] [--out FILE] [--order name|mtime] [--only GLOB] [--force] [--no-convert] [--no-merge]
```

- `mcdx validate FILE...` checks each `.mcdx` is readable and that every math
  region round-trips through text notation; `--prime` additionally opens a
  temporary copy in Mathcad Prime and fails if Prime rejects it or re-encodes
  math differently. Exits 1 on any failure.
- `mcdx stats --fail-on-gaps` exits 1 when any region fails round-trip or a
  file cannot be read (useful in CI).
- `mcdx set-math` / `set-text` / `add-math` / `move` are the CLI equivalents
  of the MCP edit tools; errors (bad math, unknown region) exit 1 and leave the
  file unchanged (writes are atomic).
- `mcdx diff` compares region content (type + math/text, in document order)
  plus header/footer text, ignoring layout coordinates and region ids.
- `mcdx export` defaults to PDF next to the source; `--xps` exports XPS
  directly. `mcdx reload` reloads the open worksheet in Prime. `mcdx recalc`
  recalculates in Prime and optionally saves Prime's recalculated `.mcdx`.
- `mcdx batch-pdf` delegates to `hooks/mathcad-final` with
  `MATHCAD_WORK_DIR` set to DIR.

`mcdx convert` with no path converts everything under `$MATHCAD_WORK_DIR`
(default `~/Mathcad`) into `<dir>/.xml/<relative path>/`. `mcdx watch` watches
recursively (`IN_CLOSE_WRITE`), debounces (`--debounce`, default 1.5 s), skips
unchanged hashes, and has `--no-initial` to skip existing files at startup.
There is no background service; run `mcdx watch` in a terminal when needed.

`show` also works as a git textconv so `git diff` shows math changes instead
of "binary files differ":

```bash
git config diff.mcdx.textconv "mcdx show"
echo "*.mcdx diff=mcdx" >> .gitattributes
```

---

## 9. Hook workflow (`hooks/`)

Separate from MCP; see `hooks/README.md` for full docs. Summary:

- XML/YAML conversion is done with the CLI: `mcdx convert` (one-shot) or
  `mcdx watch` (foreground watcher, Ctrl-C to stop). Each `.mcdx` becomes
  `<dir>/.xml/<name>/worksheet.yaml` (+ raw `worksheet.xml`, `assets/`,
  `meta.json`). There is no automatic background service.
- `mathcad-xml [FILE...]` is a thin wrapper around `mcdx convert` for the
  configured work folder.
- `mathcad-final` exports all `.mcdx` in the work folder via Mathcad → XPS →
  PDF (PyMuPDF) and merges them with `pdfunite`; options include
  `--order name|mtime`, `--only GLOB`, `--force`, `--out FILE`,
  `--no-convert`, `--no-merge`. The same is available as `mcdx batch-pdf`.

---

## 10. Error handling and troubleshooting

| Symptom | Cause / fix |
|---|---|
| `cannot parse math string ...` (`RepackError`) | Invalid text notation; run `check_math` and fix syntax. Region unchanged. |
| `ToolError: ... has unsaved changes; save_worksheet first or pass discard=true` | Session has unsaved edits. Save first, or pass `discard=true` to `reopen_worksheet`/`close_worksheet` if throwing them away is intended. |
| `ToolError: ... already exists; pass overwrite=true` | Target file exists for `save_worksheet`/export/recalculate. Pass `overwrite=true` or choose a new path. |
| `no region with id ...` / `no header text region with id ...` | Wrong/renumbered id. Re-run `list_regions` / `read_header` / `read_footer`. |
| `region ... is inline math inside a text region; ...` | Inline math can't be moved/deleted alone; edit or delete/move the parent text region. |
| `Mathcad Prime is not available (see prime_check.py for configuration)` | Set `MCDX_WINE`, `WINEPREFIX`, `MCDX_PRIME_DIR` and make sure Prime is running. |
| `Mathcad export failed: ...` | Prime not running, or try again; check `verify_in_prime`/`reload_in_prime` first. |
| `PyMuPDF not installed` | Install with `python3 -m pip install --target .pylibs pymupdf` (or use `export_xps`). |
| Prime rejects a file / shows error badges | Use `verify_in_prime(path)`; new regions created by tools include their XAML package/relationships and non-overlapping placement. |

---

## 11. Tests

```bash
PYTHONPATH=.pylibs python3 -m pytest -q
# or after pip install -e ".[dev]": python -m pytest
```

The suite uses `5.57.mcdx` as golden file (byte-identical unedited round
trip, edit isolation, notation round-trip). Prime end-to-end tests are
opt-in: `MCDX_PRIME=1 python -m pytest -m prime`.
