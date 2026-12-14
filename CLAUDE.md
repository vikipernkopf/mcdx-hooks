# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project

Converts Mathcad Prime `.mcdx` worksheets (ZIP/OPC package with XML math) into an editable `worksheet.yaml` and back. Plain Python 3.10+ scripts, dependencies `lxml` and `PyYAML` (`requirements.txt`); this fork checkout keeps extra packages (pytest, mcp, pymupdf) in `.pylibs/` (gitignored) rather than a `.venv/`.

## Fork

This repository (`vikipernkopf/mcdx-hooks`) is a fork of upstream
[`LPuehringerStudent/MCXD-Converter`](https://github.com/LPuehringerStudent/MCXD-Converter).
The goal is to stay merge-friendly with upstream while adding a few
fork-only tools:

- **`hooks/`** — the Mathcad/Wine workflow: XML/YAML conversion via the CLI
  (`mcdx convert` / `mcdx watch`, wrapped by `hooks/mathcad-xml`) and a PDF
  pipeline (`mathcad-final`, `export_all.vbs`, `xps_to_pdf.py`). Its docs are
  in `hooks/README.md`; the root `README.md` keeps upstream's text and only
  adds a "Fork additions" pointer at the top.
- **Extended Worksheet/MCP tools** — header and footer reading/editing
  (`read_header`/`set_header_text`/`add_header_text`, `read_footer`/
  `set_footer_text`/`add_footer_text`), body text creation (`add_text`),
  region moving (`move_region`), and Mathcad Prime integration
  (`verify_in_prime`, `reload_in_prime`).

**Licensing:** the repository as a whole is AGPL-3.0 (`LICENSE`). The
upstream converter code remains MIT (`LICENSE-MIT`, Copyright (c) 2026
Laurenz Pühringer); the attribution is in `THIRD_PARTY_NOTICES.md`. When
merging upstream changes, keep `LICENSE` as AGPL-3.0 and `LICENSE-MIT` as the
upstream MIT license (resolve any `LICENSE` add/add conflict by keeping ours)
and preserve `THIRD_PARTY_NOTICES.md`.

**Branches:** `main` is the stable, working version (pushed to GitHub);
`dev` is for experimental work (local worktree `~/Apps/mcdx-hooks-dev`).
Rebase `dev` on `main` when pulling in stable changes. The fork's `origin` is
`vikipernkopf/mcdx-hooks`; the upstream clone lives at `~/Apps/MCXD-Converter`
(remotes `origin` = upstream, `fork` = this fork).

The MCP server and hooks need packages installed outside the repo metadata:
`pip install --target .pylibs mcp pymupdf` (and `pytest` for tests) and run
with `PYTHONPATH=.pylibs`.

## Commands

```bash
source .venv/bin/activate && pip install -r requirements-dev.txt
pip install -e .                                           # installs the `mcdx` command
mcdx unpack 5.57.mcdx /tmp/out/      # -> /tmp/out/worksheet.yaml + /tmp/out/assets/
mcdx repack /tmp/out/ /tmp/out.mcdx  # --allow-fallback: keep original math on parse errors
mcdx show 5.57.mcdx                  # one line per region; also a git textconv
mcdx inspect 5.57.mcdx [--json]      # regions + header/footer (full JSON dump with --json)
mcdx stats 5.57.mcdx                 # notation coverage (--json, --fail-on-gaps)
mcdx convert [PATH...] [--out DIR] [--json]   # convert .mcdx to .xml/<name>/{worksheet.yaml, worksheet.xml, assets/, meta.json}
mcdx watch [PATH]                    # foreground watcher: convert saved .mcdx files (pyinotify)
mcdx validate PATH... [--prime]      # validate worksheets (alias: check); --prime verifies in Mathcad Prime
mcdx diff a.mcdx b.mcdx              # content diff ignoring layout/region ids (exit 1 if different)
mcdx set-math FILE REGION EXPR [--out PATH]       # edit math region in place
mcdx set-text FILE REGION TEXT [--out PATH]       # edit text region in place
mcdx add-math FILE EXPR [--after ID] [--out PATH] # add math region
mcdx move FILE REGION [--after ID] [--before ID] [--top N] [--left N] [--out PATH]
mcdx export FILE [--pdf|--xps] [--out PATH] [--overwrite]  # export via Mathcad Prime
mcdx reload FILE [--force]           # reload open worksheet in Mathcad Prime
mcdx recalc FILE [--out PATH] [--overwrite]      # recalculate in Mathcad Prime
mcdx batch-pdf [DIR] [--out FILE] [--order name|mtime] [--only GLOB] [--force] [--no-convert] [--no-merge]
python -m pytest                                          # single test: python -m pytest tests/test_notation.py -k region-16
```

No linter or build config. Tests use `5.57.mcdx` as the golden file (`tests/conftest.py` has `canonical()` = exclusive C14N for XML comparison). `tests/test_notation.py` round-trips every math region MathML → text → MathML; `KNOWN_GAPS` there are strict xfails, so when a notation fix makes one pass, remove its entry. `tests/test_prime.py` (marker `prime`, opt-in via `MCDX_PRIME=1`) runs files through the user's real Prime 12 under Wine via `prime_check.check_in_prime` (C# harness in `prime_harness/`, automation API: Open → Synchronize → SaveAs → Close; attaches to the running Prime and takes about 2 s). Prime rewrites all parts and layout on save, so compare `math_by_region` of Prime's re-save of the original against Prime's re-save of ours. Notation changes can also be checked directly:

```bash
python3 -c "from math_notation import string_to_mathml, mathml_to_string as m; print(m(string_to_mathml('f(x) := sqrt(x)')))"
```

## Architecture

Flat layout:

- `mcdx_utils.py` — Mathcad/OPC namespace map (`NS`, `WORKSHEET_NSMAP`, `MATH_NS`, `WS_NS`, `XAML_NS`), XML parse/serialize, ZIP extract/create.
- `mcdx_regions.py` — region-level XML logic: `region_to_dict` (region → YAML dict), `dict_to_region` (dict → region, verbatim where unedited), `math_from_string`, `RepackError`, `worksheet_root` (namespace-safe root builder).
- `mcdx_worksheet.py` — `Worksheet`: in-memory read/edit API (`open`, `regions`, `set_math`, `set_text`, `add_math`, `add_text`, `move`, `delete`, `save`) plus page-part helpers (`header_regions`/`set_header_text`/`add_header_text`, `footer_regions`/`set_footer_text`/`add_footer_text`). Holds ZIP entries in original order; unedited save returns the original bytes; per-region first-seen math kept in `_originals` for label transfer. Header/footer parts are parsed separately in `_part_roots` and only rewritten in `to_bytes` when modified. New text regions (body/header/footer) get a globally unique region id, a generated `mathcad/xaml/FlowDocumentN.XamlPackage` (paragraph text), a `flowDocument` relationship in `mathcad/_rels/<part>.xml.rels` matching `<text item-idref>`, and are placed below existing regions in that part.
- `mcdx_xaml.py` — text of text regions. Prime keeps it in `mathcad/xaml/*.XamlPackage` (linked via `item-idref` → `worksheet.xml.rels`); the worksheet `FlowDocument` is an empty placeholder. Prime 12 uses the placeholder if it has content, so edits go there; reads need the package (`text_lookup`). New regions created by `mcdx_worksheet` write both the package and an inline `FlowDocument`.
- `mcdx_cli.py` — the `mcdx` command (`unpack`, `repack`, `show`, `inspect`, `stats`, `convert`, `watch`, `validate`/`check`, `set-math`, `set-text`, `add-math`, `move`, `diff`, `export`, `reload`, `recalc`, `batch-pdf`); `mcdx_converter.main` delegates to it. `convert` writes the `.xml/<rel>/{worksheet.yaml, worksheet.xml, assets/, meta.json}` tree used by the hooks workflow; `watch` is a foreground pyinotify watcher (no systemd service). `validate --prime`, `export`, `reload`, `recalc` import `prime_check` lazily; `batch-pdf` delegates to `hooks/mathcad-final` with `MATHCAD_WORK_DIR` set.
- `mcdx_mcp.py` — MCP server (`mcdx-mcp`, MCP Python SDK v2: `MCPServer`, `ToolError`; tools return `TypedDict`s so clients get structured output). Sessions: module-level `SESSIONS` dict keyed by absolute path. Tools: `open_worksheet`, `list_regions`, `read_region`, `edit_math`, `edit_text`, `add_math`, `add_text`, `move_region`, `delete_region`, `check_math`, `notation_help`, `save_worksheet`, `close_worksheet`, `list_open_worksheets`, `reopen_worksheet`, header/footer tools (`read_header`, `set_header_text`, `add_header_text`, `delete_header_region`, `read_footer`, `set_footer_text`, `add_footer_text`, `delete_footer_region`), and (when `prime_check` imports) `verify_in_prime`, `reload_in_prime`, `export_pdf`, `export_xps`, `recalculate_in_prime`. `verify_in_prime` compares math regions by document position because Prime renumbers region ids on save, and labels each difference `math` or `attributes`; `reload_in_prime` closes the open copy in Prime (refusing unsaved changes unless `force=true`) and reopens it from disk; `export_pdf`/`export_xps` export the current session bytes via Prime (XPS→PDF with PyMuPDF); `recalculate_in_prime` synchronizes in Prime and can save Prime's recalculated `.mcdx`. Tests drive it in-process with `mcp.Client(mcdx_mcp.server)` (anyio).
- `mcdx_converter.py` — `unpack`/`repack` implementation (YAML ↔ package). Unpack extracts the whole ZIP into `assets/`, then reads only `mathcad/worksheet.xml` and turns each `<region>` into a YAML dict via `region_to_dict` (types: `math`, `text`, `plot`, `unknown`). Repack rebuilds `worksheet.xml` from YAML via `dict_to_region`, copies `assets/` verbatim and overwrites `mathcad/worksheet.xml` in the copy. Everything else in the package (results, settings, XAML FlowDocuments, rels) passes through untouched.
- `math_notation.py` — bidirectional Mathcad MathML (`ml:` namespace) ↔ text notation, built around a dataclass AST (`Define`, `SymEval`, `Apply`, `Command`, `Eval`, …):
  - MathML → AST: `mathml_to_ast`; AST → string: `_ast_to_string` (driven by `PRECEDENCE` / `INFIX_OPS` and `_paren_if_needed`).
  - string → AST: regex `tokenize` + recursive-descent `Parser` (`parse_assign` → `parse_arrow` → `parse_pipe` → `parse_equal` → add/mul/power/unary/postfix/primary); AST → MathML: `_ast_to_mathml`.
  - Public entry points: `mathml_to_string`, `string_to_mathml`.

**Repack fidelity:** repack uses the unpacked `assets/mathcad/worksheet.xml` as the reference. A region whose YAML matches `region_to_dict(original)` (ignoring `original_xml`) is copied verbatim; in an edited region, parts that weren't edited (math string, text) are still taken from the original. If nothing changed, worksheet.xml is not rewritten at all (byte-identical). Edited math goes through `math_from_string`, which also copies `ml:id` attributes (`labels`, …) from the original via `transfer_id_attributes`, matching ids by name and occurrence. An unparseable edited string is a `RepackError` (exit 1, nothing written) unless `--allow-fallback`. The YAML `original_xml` (base64) is only the fallback when there is no matching region in assets. Unsupported constructs (programming blocks, units, plots) survive untouched as long as they aren't edited.

**Nested regions:** inline math inside text lives at `region/text/regions/region`. Unpack lists every region flat (`.//region`, document order) and marks nested ones with `parent_region_id` (informational). Repack puts only top-level regions into `<regions>`; nested ones stay inside their parent's copy and edited ones are swapped in by region-id.

**Namespaces:** Prime binds both the default namespace and `ws` to the worksheet namespace. lxml gives moved/appended elements the first matching declaration, so the output root is built with the default namespace declared first (otherwise every region becomes `ws:region`). Math elements are created with `nsmap={"ml": MATH_NS}` (`_make_math`) so they never get `ns0:`.

**Adding an operator/construct** touches all four directions in `math_notation.py`: `mathml_to_ast`, `_ast_to_string` (plus `PRECEDENCE`/`INFIX_OPS` for infix ops), the tokenizer/`Parser`, and `_ast_to_mathml`. The string form must parse back to the same MathML, or round-trips silently fall back to `original_xml`. Update the notation table in `README.md` too. Conventions: `{...}` is grouping that precedence needs but Prime only implies (fraction parts, exponents), `(...)` is an explicit `ml:parens`; `-1` directly before a number is a literal `ml:real -1` (Prime stores typed numbers that way), `neg(1)` is negation of a literal; `2π` is `ml:scale`; a trailing `=` is `ml:eval` (inside `:=` too).
