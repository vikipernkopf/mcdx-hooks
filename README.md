# MCDX Converter

> **Fork additions:** this fork also contains the `hooks/` workflow
> (automatic XML/YAML export on save, plus PDF export and merging) — see
> [hooks/README.md](hooks/README.md).

Convert Mathcad Prime `.mcdx` files into editable text and back again.

Mathcad Prime stores worksheets in a ZIP-based OPC format with XML math expressions. This tool lets you **unpack** a `.mcdx` into a human-readable YAML representation, edit the math with any text editor, and **repack** it into a valid `.mcdx` that Mathcad Prime can open.

## Requirements

- Python 3.10+
- `lxml`
- `PyYAML`

Install dependencies:

```bash
pip install lxml pyyaml
```

Or use the provided virtual environment:

```bash
python3 -m venv .venv
source .venv/bin/activate  # On Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

Or install the `mcdx` command (into the active environment):

```bash
pip install -e .            # add [dev] for pytest
```

## Usage

`mcdx <command>` and `python3 mcdx_converter.py <command>` are the same tool.

### Look at a worksheet

```bash
mcdx show input.mcdx
```

```
[0] text: 5.57
[1] math: f(x) := 1 / sqrt(2 * π) * e^(-(x^2 / 2))
[11] math: N := [[33.18], [0]]
[14] text: < 0 ->
  [15] math: f''(0) -> -sqrt(2) / (2 * sqrt(π))
```

Inline math inside a text block is indented under it.

### Diff worksheets in git

`show` doubles as a git text converter, so `git diff` and `git log -p` show changed math instead of "binary files differ":

```bash
git config diff.mcdx.textconv "mcdx show"
echo "*.mcdx diff=mcdx" >> .gitattributes
```

### Notation coverage

```bash
mcdx stats path/to/worksheets/          # or --json
```

This reports how many math regions survive the text notation unchanged, which MathML tags are involved in the failures, and lists each failing region. Use it on your own worksheets to see what the notation does not cover yet.

### Unpack a `.mcdx` file

```bash
mcdx unpack input.mcdx output_directory/
```

This creates:
- `output_directory/worksheet.yaml` — editable representation of all worksheet regions
- `output_directory/assets/` — all other files from the `.mcdx` ZIP (settings, results, XAML, etc.)

### Edit the worksheet

Open `worksheet.yaml` in any text editor. Math regions appear as readable strings like:

```yaml
- type: math
  region_id: '1'
  math_string: f(x) := 1 / sqrt(2 * π) * e^(-(x^2 / 2))
```

You can modify `math_string` directly. Math written inline in a text block appears as its own region with `parent_region_id` pointing at the text region; it stays inside that text on repack. Supported notation includes:

| Notation | Meaning |
|----------|---------|
| `x := expr` | Definition |
| `f(x) := expr` | Function definition |
| `H := [[a], [b]]` | Matrix definition (rows of columns) |
| `W[i] := expr` | Indexed variable definition |
| `x := expr =` | Definition that also shows its value |
| `expr =` | Numeric evaluation |
| `x = 3` | Equality (e.g. an equation to solve) |
| `expr -> result` | Symbolic evaluation |
| `expr \| solve x -> result` | Symbolic evaluation with command |
| `derivative(f(x), x)` | First derivative |
| `derivative(f(x), x, 2)` | Higher-order derivative |
| `integral(f(x), x, a, b)` | Definite integral |
| `limit(f(x), x, ∞)` | Limit |
| `sqrt(x)`, `nthroot(n, x)` | Roots |
| `2π`, `3x^2` | Implicit multiplication (number followed by a term) |
| `-1` | Negative number; `-x` is negation, `neg(1)` negation of a number |
| `{a + b} / 2`, `e^{-x / 2}` | Grouping that Prime implies (fraction, exponent); not shown in Prime |
| `(a + b) / 2` | Explicit parentheses, shown in Prime |
| `π`, `e`, `∞` | Constants |

Precedence, from loosest: `:=`, `->`, `\|`, `=`/`>`, `+`/`-`, `*`/`/`/implicit multiplication, unary minus, `^`. So `-x^2` is `-(x^2)`.

If the tool can't parse a modified math string, repack stops with an error and writes nothing. Pass `--allow-fallback` to keep that region's original math instead (with a warning).

### Repack to `.mcdx`

```bash
mcdx repack output_directory/ output.mcdx
```

The resulting `output.mcdx` is a valid Mathcad Prime document. Repack compares each region with the unpacked `assets/mathcad/worksheet.xml`: regions you did not edit are copied over verbatim, and if nothing was edited the worksheet is kept byte-for-byte. Edited math keeps the identifier labels (variable/constant) of the original.

## Example

```bash
# Unpack
python3 mcdx_converter.py unpack my_sheet.mcdx my_sheet_edit/

# Edit my_sheet_edit/worksheet.yaml in your favorite editor...

# Repack
python3 mcdx_converter.py repack my_sheet_edit/ my_sheet_modified.mcdx
```

## What is preserved

- **Math regions**: Converted to editable strings. Unedited regions are written back exactly as they were.
- **Text regions**: Plain text is extracted (from the region's XAML package in `mathcad/xaml/`) and editable. Unedited text keeps its formatting; edited text becomes plain text in the region's font, which Prime 12 accepts.
- **Plot regions**: Preserved exactly via original XML (plot editing is not yet supported in YAML).
- **All other files** (settings, results, headers, footers, relationships): Copied unchanged from `assets/`.

## Limitations

- Only a subset of Mathcad's math constructs are supported for editable round-trip. Complex programming (if/for/while), units, 3D plots, and embedded Excel components are preserved but not editable in YAML.
- `result.xml` (cached calculation results) is preserved as-is. Mathcad Prime will recalculate the sheet if the cached results are stale.
- Editing a math region rebuilds it from the text notation. Some constructs come back as an equivalent but differently encoded expression (for example `2π` as an explicit multiplication); `tests/test_notation.py` lists the known gaps.

## MCP server

`mcdx-mcp` lets an MCP client (Claude Code, Claude Desktop, …) open, read, edit and save worksheets.

```bash
pip install -e ".[mcp]"
claude mcp add mcdx -- "$(pwd)/.venv/bin/mcdx-mcp"      # Claude Code
```

Or in an MCP config file:

```json
{ "mcpServers": { "mcdx": { "command": "/path/to/MCXD-Converter/.venv/bin/mcdx-mcp" } } }
```

| Tool | What it does |
|------|--------------|
| `open_worksheet(path)` | open a `.mcdx` (absolute path) |
| `list_regions(path)` | id, type, parent (for inline math) and content of every region |
| `read_region(path, region_id)` | all fields of one region |
| `edit_math(path, region_id, math)` | replace an expression; fails cleanly if it doesn't parse |
| `edit_text(path, region_id, text)` | replace a text region's text |
| `add_math(path, math, after?)` | add a math region below another (or at the end) |
| `delete_region(path, region_id)` | delete a region |
| `check_math(math)` | validate an expression without touching a file |
| `notation_help()` | the notation table |
| `save_worksheet(path, out_path?, overwrite?)` | write to disk; replacing a file needs `overwrite=true` |
| `close_worksheet(path, discard?)` | forget a worksheet; refuses unsaved edits unless `discard=true` |
| `verify_in_prime(path)` | open the current state (unsaved edits included) in Mathcad Prime, recalculate, and report whether Prime accepted it and which regions it re-encoded. Only when `prime_check.py` is present and Prime runs (see "Checking in Mathcad Prime") |

Edits stay in memory until `save_worksheet`. Errors (bad math, unknown region, existing file) come back as tool errors the model can read and correct.

## Python API

```python
from mcdx_worksheet import Worksheet

ws = Worksheet.open("sheet.mcdx")
for r in ws.regions():                       # same fields as in worksheet.yaml
    print(r["region_id"], r["type"], r.get("math_string") or r.get("text"))
ws.set_math("11", "N := [[1], [2]]")         # RepackError if it doesn't parse; region unchanged
new_id = ws.add_math("z := N[1] * 2", after="11")
ws.set_text("0", "Results")
ws.delete("12")                              # inline math inside text can't be deleted alone
ws.save("sheet-edited.mcdx")                 # existing files need overwrite=True
```

Prime renumbers region ids in document order when it saves, so ids are only stable within one file version.

## Tests

```bash
pip install -r requirements-dev.txt
python -m pytest
```

The tests use `5.57.mcdx` as a golden file: an unedited round trip must be byte-identical, an edit may only change the edited region, and every math region must survive MathML → text → MathML. Regions that don't yet are listed in `KNOWN_GAPS` in `tests/test_notation.py` as strict xfails, so fixing one forces its entry to be removed.

## Checking in Mathcad Prime

`prime_check.py` opens a file in a real Mathcad Prime (tested with Prime 12 under Wine on Linux) through Prime's automation API. Prime opens a temporary copy, recalculates it and saves it again. Prime has to be running, and the .NET 8 SDK is needed to build the small C# harness in `prime_harness/` (it is built automatically on first use).

```python
from prime_check import check_in_prime, math_by_region
result = check_in_prime("edited.mcdx")        # PrimeResult(loaded, saved, error, stage, resaved_path, ...)
math_by_region(result.resaved_path)           # region-id -> canonical math XML, layout ignored
```

The end-to-end tests are opt-in:

```bash
MCDX_PRIME=1 python -m pytest -m prime
```

Configuration lives in environment variables: `MCDX_WINE` (Wine binary, default `/opt/wine-cachyos/bin/wine`), `WINEPREFIX` (default `~/.local/share/wineprefixes/mathcad`) and `MCDX_PRIME_DIR`. When Prime re-saves a file it rewrites every part and re-lays out regions, so compare math content (`math_by_region`) against Prime's re-save of the original, not against the original bytes.

## Files

- `mcdx_converter.py` — Main CLI tool (unpack / repack)
- `math_notation.py` — Bidirectional MathML ↔ readable string converter
- `mcdx_utils.py` — ZIP/OPC and XML helpers
- `prime_check.py`, `prime_harness/` — end-to-end check in Mathcad Prime (Wine + automation API)
