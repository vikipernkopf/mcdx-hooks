"""MCP server for reading and editing Mathcad Prime .mcdx worksheets.

Run it over stdio with the ``mcdx-mcp`` command (or ``python mcdx_mcp.py``).
Worksheets are held in memory per path. Nothing is written to disk until
``save_worksheet`` is called, and existing files are only replaced with
``overwrite=True``.
"""

import copy
import os
import tempfile
import zipfile
from typing import Any, Dict, List, Optional

from typing_extensions import TypedDict

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from lxml import etree

from mcdx_regions import RepackError
from mcdx_utils import WS_NS
from mcdx_worksheet import Worksheet
from math_notation import mathml_to_string, string_to_mathml

INSTRUCTIONS = """\
Edit Mathcad Prime worksheets (.mcdx). Workflow: open_worksheet -> list_regions ->
read_region / edit_math / edit_text / add_math / add_text / move_region / delete_region -> save_worksheet.
Header text: read_header / set_header_text / add_header_text / delete_header_region.
Footer text: read_footer / set_footer_text / add_footer_text / delete_footer_region.
Math is written in a text notation (call notation_help); check_math validates a
string without changing anything. Edits stay in memory until save_worksheet.
Prime renumbers region ids when it saves a file, so re-list regions after reopening."""

NOTATION_HELP = """\
| Notation | Meaning |
|----------|---------|
| `x := expr` | Definition |
| `f(x, y) := expr` | Function definition |
| `H := [[a, b], [c, d]]` | Matrix (rows of columns) |
| `W[i] := expr` | Indexed variable definition |
| `expr = ` / `x = 3` | Evaluation / equality |
| `expr -> result` | Symbolic evaluation |
| `expr \\| solve x -> result` | Symbolic evaluation with keyword |
| `derivative(f(x), x)`, `derivative(f(x), x, 2)` | Derivatives |
| `integral(f(x), x, a, b)` | Definite integral |
| `limit(f(x), x, ∞)` | Limit |
| `sqrt(x)`, `nthroot(n, x)` | Roots |
| `+ - * / ^`, `>` | Operators |
| `π`, `e`, `∞` | Constants |

Units, programming blocks and plots are not editable: regions using them are
kept verbatim unless you replace them."""

server = MCPServer("mcdx", instructions=INSTRUCTIONS)

SESSIONS: Dict[str, Worksheet] = {}

class RegionSummary(TypedDict):
    id: str
    type: str
    parent_id: Optional[str]
    content: str


class Region(TypedDict, total=False):
    region_id: str
    type: str
    parent_region_id: str
    math_string: str
    math_tag: str
    text: str
    description: str
    result_ref: Optional[str]
    item_idref: Optional[str]
    is_text_block: Optional[str]
    attributes: Dict[str, str]


class Opened(TypedDict):
    path: str
    regions: int
    dirty: bool


class RegionList(TypedDict):
    regions: List[RegionSummary]


class Edited(TypedDict):
    region: RegionSummary
    dirty: bool


class Added(TypedDict):
    region_id: str
    region: RegionSummary
    dirty: bool


class AddedText(TypedDict):
    region_id: str
    region: RegionSummary
    dirty: bool


class Deleted(TypedDict):
    deleted: str
    dirty: bool


class MathCheck(TypedDict):
    ok: bool
    error: Optional[str]
    normalized: Optional[str]


class Saved(TypedDict):
    saved_to: str


class Closed(TypedDict):
    closed: str


class OpenSession(TypedDict):
    path: str
    regions: int
    dirty: bool


class OpenSessionList(TypedDict):
    worksheets: List[OpenSession]


class HeaderRegion(TypedDict):
    region_id: str
    text: str


class Header(TypedDict):
    path: str
    regions: List[HeaderRegion]
    dirty: bool


class HeaderAdded(TypedDict):
    region_id: str
    path: str
    regions: List[HeaderRegion]
    dirty: bool


class PrimeChange(TypedDict):
    region_id: str
    kind: str  # "math": Prime reads it differently; "attributes": same math, different labels etc.
    ours: str
    prime: str


class PrimeVerification(TypedDict):
    loaded: bool
    error: Optional[str]
    seconds: float
    regions_checked: int
    changed_by_prime: List[PrimeChange]


class PrimeReload(TypedDict):
    reloaded: bool
    was_open: bool
    modified: bool
    error: Optional[str]
    seconds: float


class Exported(TypedDict):
    saved_to: str
    loaded: bool
    seconds: float


class Recalculated(TypedDict):
    calculated: bool
    error: Optional[str]
    seconds: float
    saved_to: Optional[str]


READ_ONLY = ToolAnnotations(readOnlyHint=True)
EDIT = ToolAnnotations(readOnlyHint=False, destructiveHint=False)


def _key(path: str) -> str:
    return os.path.abspath(os.path.expanduser(path))


def _sheet(path: str) -> Worksheet:
    """The open worksheet for ``path``; opens it on first use."""
    key = _key(path)
    if key not in SESSIONS:
        try:
            SESSIONS[key] = Worksheet.open(key)
        except FileNotFoundError:
            raise ToolError(f"file not found: {key}") from None
        except (OSError, ValueError) as e:
            raise ToolError(str(e)) from None
    return SESSIONS[key]


def _content(region: Dict[str, Any]) -> str:
    if region["type"] == "math":
        return region.get("math_string", "")
    if region["type"] == "text":
        return region.get("text", "")
    if region["type"] == "plot":
        return (region.get("description") or "").splitlines()[0] if region.get("description") else ""
    return ""


def _summary(region: Dict[str, Any]) -> RegionSummary:
    return {"id": region["region_id"], "type": region["type"],
            "parent_id": region.get("parent_region_id"), "content": _content(region)}


def _run(fn, *args, **kwargs):
    """Call a Worksheet method, turning its errors into tool errors."""
    try:
        return fn(*args, **kwargs)
    except KeyError as e:
        raise ToolError(e.args[0] if e.args else str(e)) from None
    except (RepackError, ValueError, FileExistsError, OSError) as e:
        raise ToolError(str(e)) from None


@server.tool(annotations=READ_ONLY)
def open_worksheet(path: str) -> Opened:
    """Open a .mcdx worksheet (absolute path) and return how many regions it has."""
    ws = _sheet(path)
    return {"path": _key(path), "regions": len(ws.regions()), "dirty": ws.dirty}


@server.tool(annotations=READ_ONLY)
def list_regions(path: str) -> RegionList:
    """List all regions in document order: id, type (math/text/plot/unknown),
    parent_id (set for inline math inside a text region) and content (math in
    text notation, or plain text)."""
    ws = _sheet(path)
    return {"regions": [_summary(r) for r in ws.regions()]}


@server.tool(annotations=READ_ONLY)
def list_open_worksheets() -> OpenSessionList:
    """List worksheets currently held in memory by this server (path, region
    count, whether they have unsaved edits)."""
    return {"worksheets": [
        {"path": path, "regions": len(ws.regions()), "dirty": ws.dirty}
        for path, ws in SESSIONS.items()
    ]}


@server.tool(annotations=READ_ONLY)
def read_region(path: str, region_id: str) -> Region:
    """All fields of one region, including layout attributes."""
    return _run(_sheet(path).region, region_id)


@server.tool(annotations=EDIT)
def edit_math(path: str, region_id: str, math: str) -> Edited:
    """Replace a math region's expression (text notation, see notation_help).
    Fails without changing anything if the expression doesn't parse."""
    ws = _sheet(path)
    _run(ws.set_math, region_id, math)
    return {"region": _summary(ws.region(region_id)), "dirty": ws.dirty}


@server.tool(annotations=EDIT)
def edit_text(path: str, region_id: str, text: str) -> Edited:
    """Replace a text region's text (becomes plain text in the region's font).
    Inline math inside the region is kept."""
    ws = _sheet(path)
    _run(ws.set_text, region_id, text)
    return {"region": _summary(ws.region(region_id)), "dirty": ws.dirty}


@server.tool(annotations=READ_ONLY)
def read_header(path: str) -> Header:
    """Text regions in the page header, in document order."""
    ws = _sheet(path)
    return {"path": _key(path), "regions": ws.header_regions(), "dirty": ws.dirty}


@server.tool(annotations=EDIT)
def set_header_text(path: str, text: str, region_id: Optional[str] = None) -> Header:
    """Replace a header region's text (default: the first header region).
    The region keeps its font and layout attributes."""
    ws = _sheet(path)
    _run(ws.set_header_text, text, region_id)
    return {"path": _key(path), "regions": ws.header_regions(), "dirty": ws.dirty}


@server.tool(annotations=EDIT)
def add_header_text(path: str, text: str) -> HeaderAdded:
    """Add a new text region to the page header (also works when the header
    has no text region yet). Returns the new region's id."""
    ws = _sheet(path)
    rid = _run(ws.add_header_text, text)
    return {"region_id": rid, "path": _key(path), "regions": ws.header_regions(), "dirty": ws.dirty}


@server.tool(annotations=READ_ONLY)
def read_footer(path: str) -> Header:
    """Text regions in the page footer, in document order."""
    ws = _sheet(path)
    return {"path": _key(path), "regions": ws.footer_regions(), "dirty": ws.dirty}


@server.tool(annotations=EDIT)
def set_footer_text(path: str, text: str, region_id: Optional[str] = None) -> Header:
    """Replace a footer region's text (default: the first footer region).
    The region keeps its font and layout attributes."""
    ws = _sheet(path)
    _run(ws.set_footer_text, text, region_id)
    return {"path": _key(path), "regions": ws.footer_regions(), "dirty": ws.dirty}


@server.tool(annotations=EDIT)
def add_footer_text(path: str, text: str) -> HeaderAdded:
    """Add a new text region to the page footer (also works when the footer
    has no text region yet). Returns the new region's id."""
    ws = _sheet(path)
    rid = _run(ws.add_footer_text, text)
    return {"region_id": rid, "path": _key(path), "regions": ws.footer_regions(), "dirty": ws.dirty}


@server.tool(annotations=EDIT)
def add_text(path: str, text: str, after: Optional[str] = None) -> AddedText:
    """Add a new text region below region ``after`` (default: at the end).
    Returns the new region's id."""
    ws = _sheet(path)
    rid = _run(ws.add_text, text, after)
    return {"region_id": rid, "region": _summary(ws.region(rid)), "dirty": ws.dirty}


@server.tool(annotations=EDIT)
def add_math(path: str, math: str, after: Optional[str] = None) -> Added:
    """Add a math region below region ``after`` (default: at the end). Returns its id."""
    ws = _sheet(path)
    rid = _run(ws.add_math, math, after)
    return {"region_id": rid, "region": _summary(ws.region(rid)), "dirty": ws.dirty}


@server.tool(annotations=EDIT)
def move_region(path: str, region_id: str, after: Optional[str] = None,
                before: Optional[str] = None, top: Optional[float] = None,
                left: Optional[float] = None) -> Edited:
    """Move a region: set document order with ``after`` or ``before`` (next to
    another region) and/or set its position with ``top`` / ``left`` (layout
    units, 1/96 inch). Inline math can't be moved on its own."""
    ws = _sheet(path)
    _run(ws.move, region_id, after=after, before=before, top=top, left=left)
    return {"region": _summary(ws.region(region_id)), "dirty": ws.dirty}


@server.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True))
def delete_region(path: str, region_id: str) -> Deleted:
    """Delete a region (a text region's inline math goes with it). Inline math
    can't be deleted on its own."""
    ws = _sheet(path)
    _run(ws.delete, region_id)
    return {"deleted": region_id, "dirty": ws.dirty}


@server.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True))
def delete_header_region(path: str, region_id: str) -> Deleted:
    """Delete a text region from the page header (its XAML package and
    relationship are removed too)."""
    ws = _sheet(path)
    _run(ws.delete_header_region, region_id)
    return {"deleted": region_id, "dirty": ws.dirty}


@server.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True))
def delete_footer_region(path: str, region_id: str) -> Deleted:
    """Delete a text region from the page footer (its XAML package and
    relationship are removed too)."""
    ws = _sheet(path)
    _run(ws.delete_footer_region, region_id)
    return {"deleted": region_id, "dirty": ws.dirty}


@server.tool(annotations=READ_ONLY)
def check_math(math: str) -> MathCheck:
    """Check that an expression parses, without touching any worksheet.
    ``normalized`` is how it will read back after saving."""
    try:
        normalized = mathml_to_string(string_to_mathml(math))
    except Exception as e:  # noqa: BLE001 - report any parse failure
        return {"ok": False, "error": f"{type(e).__name__}: {e}", "normalized": None}
    return {"ok": True, "error": None, "normalized": normalized}


@server.tool(annotations=READ_ONLY)
def notation_help() -> str:
    """The text notation used for math in this server."""
    return NOTATION_HELP


@server.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=True))
def save_worksheet(path: str, out_path: Optional[str] = None, overwrite: bool = False) -> Saved:
    """Write the worksheet to ``out_path`` (default: back to ``path``).
    Replacing an existing file, including the original, needs overwrite=true."""
    ws = _sheet(path)
    target = _key(out_path) if out_path else None
    saved = _run(ws.save, target, overwrite)
    return {"saved_to": saved}


@server.tool(annotations=EDIT)
def reopen_worksheet(path: str, discard: bool = False) -> Opened:
    """Forget the cached in-memory copy of a worksheet and load it again from
    disk (e.g. after Mathcad or another tool changed the file). Refuses if the
    cached copy has unsaved edits unless discard=true."""
    key = _key(path)
    existing = SESSIONS.get(key)
    if existing is not None and existing.dirty and not discard:
        raise ToolError(f"{key} has unsaved changes; save_worksheet first or pass discard=true")
    SESSIONS.pop(key, None)
    ws = _sheet(key)
    return {"path": key, "regions": len(ws.regions()), "dirty": ws.dirty}


@server.tool(annotations=READ_ONLY)
def close_worksheet(path: str, discard: bool = False) -> Closed:
    """Forget an open worksheet. Refuses if it has unsaved edits, unless discard=true."""
    key = _key(path)
    ws = SESSIONS.get(key)
    if ws is not None and ws.dirty and not discard:
        raise ToolError(f"{key} has unsaved changes; save_worksheet first or pass discard=true")
    SESSIONS.pop(key, None)
    return {"closed": key}


try:  # optional: only with the Prime harness (prime_check.py) installed
    import prime_check
except ImportError:  # pragma: no cover
    prime_check = None


def _math_in_order(data: bytes) -> List[tuple]:
    """(region-id, canonical math XML) for each math region, in document order.

    Prime renumbers region ids when it saves, so files are compared by position.
    """
    with zipfile.ZipFile(_bytes_io(data)) as z:
        root = etree.fromstring(z.read("mathcad/worksheet.xml"))
    result = []
    for region in root.iter(f"{{{WS_NS}}}region"):
        math = region.find(f"{{{WS_NS}}}math")
        if math is not None and len(math):
            result.append((region.get("region-id"), math[0]))
    return result


def _bytes_io(data: bytes):
    import io
    return io.BytesIO(data)


def _c14n(elem) -> bytes:
    return etree.tostring(copy.deepcopy(elem), method="c14n", exclusive=True)


if prime_check is not None:
    @server.tool(annotations=READ_ONLY)
    def verify_in_prime(path: str) -> PrimeVerification:
        """Open the worksheet as it is now (unsaved edits included) in Mathcad Prime,
        recalculate it and save a copy. Reports whether Prime accepted it and which
        math regions Prime re-encoded differently from what we wrote. Needs Mathcad
        Prime (under Wine) running; takes a few seconds. Nothing is written to ``path``."""
        if not prime_check.prime_available():
            raise ToolError("Mathcad Prime is not available (see prime_check.py for configuration)")
        ws = _sheet(path)
        data = ws.to_bytes()
        with tempfile.TemporaryDirectory(prefix="mcdx-verify-") as tmp:
            ours = os.path.join(tmp, "worksheet.mcdx")
            with open(ours, "wb") as f:
                f.write(data)
            result = prime_check.check_in_prime(ours, keep_dir=os.path.join(tmp, "prime"))
            changes: List[PrimeChange] = []
            checked = 0
            if result.loaded and result.resaved_path:
                with open(result.resaved_path, "rb") as f:
                    theirs = _math_in_order(f.read())
                mine = _math_in_order(data)
                checked = len(mine)
                if len(theirs) != len(mine):
                    changes.append({"region_id": "*", "kind": "math", "ours": f"{len(mine)} math regions",
                                    "prime": f"{len(theirs)} math regions"})
                for (rid, a), (_, b) in zip(mine, theirs):
                    if _c14n(a) != _c14n(b):
                        ours_text, prime_text = mathml_to_string(a), mathml_to_string(b)
                        kind = "attributes" if ours_text == prime_text else "math"
                        changes.append({"region_id": rid, "kind": kind, "ours": ours_text, "prime": prime_text})
        return {"loaded": result.loaded, "error": result.error, "seconds": round(result.seconds, 1),
                "regions_checked": checked, "changed_by_prime": changes}

    @server.tool(annotations=EDIT)
    def reload_in_prime(path: str, force: bool = False) -> PrimeReload:
        """Reload the worksheet from disk in the running Mathcad Prime window
        (closes its open copy and reopens the file). Refuses if Prime reports
        unsaved changes unless force=true, which discards them. Needs Mathcad
        Prime (under Wine) running; takes a few seconds."""
        if not prime_check.prime_available():
            raise ToolError("Mathcad Prime is not available (see prime_check.py for configuration)")
        result = prime_check.reload_in_prime(path, force=force)
        return {"reloaded": result.reloaded, "was_open": result.was_open,
                "modified": result.modified, "error": result.error,
                "seconds": round(result.seconds, 1)}

    def _export_with_prime(path: str, out_path: Optional[str], overwrite: bool,
                           fmt: str) -> Exported:
        if not prime_check.prime_available():
            raise ToolError("Mathcad Prime is not available (see prime_check.py for configuration)")
        ws = _sheet(path)
        data = ws.to_bytes()
        key = _key(path)
        target = _key(out_path) if out_path else os.path.splitext(key)[0] + "." + fmt
        if os.path.exists(target) and not overwrite:
            raise ToolError(f"{target} already exists; pass overwrite=true")
        os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
        with tempfile.TemporaryDirectory(prefix="mcdx-export-") as tmp:
            src = os.path.join(tmp, "worksheet.mcdx")
            with open(src, "wb") as f:
                f.write(data)
            xps = os.path.join(tmp, "worksheet.xps")
            result = prime_check.export_in_prime(src, xps)
            if not result.loaded or not result.saved or result.error or not os.path.exists(xps):
                raise ToolError(f"Mathcad export failed: {result.error or result.stage}")
            fd, tmp_out = tempfile.mkstemp(dir=os.path.dirname(target) or ".", suffix="." + fmt)
            os.close(fd)
            umask = os.umask(0)
            os.umask(umask)
            os.chmod(tmp_out, 0o666 & ~umask)
            try:
                if fmt == "pdf":
                    try:
                        import pymupdf
                    except ModuleNotFoundError:
                        import sys
                        sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".pylibs"))
                        try:
                            import pymupdf
                        except ModuleNotFoundError:
                            raise ToolError("PyMuPDF not installed (pip install --target .pylibs pymupdf)") from None
                    doc = pymupdf.open(xps)
                    try:
                        doc.save(tmp_out, garbage=3, deflate=True)
                    finally:
                        doc.close()
                else:
                    import shutil
                    shutil.copyfile(xps, tmp_out)
                os.replace(tmp_out, target)
            except BaseException:
                if os.path.exists(tmp_out):
                    os.remove(tmp_out)
                raise
        return {"saved_to": target, "loaded": True, "seconds": round(result.seconds, 1)}

    @server.tool(annotations=EDIT)
    def export_pdf(path: str, out_path: Optional[str] = None, overwrite: bool = False) -> Exported:
        """Recalculate the worksheet in Mathcad Prime and export it to PDF
        (unsaved edits in the MCP session are included). Default output is next
        to the .mcdx with a .pdf extension. Needs Prime running and PyMuPDF."""
        return _export_with_prime(path, out_path, overwrite, "pdf")

    @server.tool(annotations=EDIT)
    def export_xps(path: str, out_path: Optional[str] = None, overwrite: bool = False) -> Exported:
        """Recalculate the worksheet in Mathcad Prime and export it to XPS
        (unsaved edits in the MCP session are included). Default output is next
        to the .mcdx with a .xps extension. Needs Prime running."""
        return _export_with_prime(path, out_path, overwrite, "xps")

    @server.tool(annotations=EDIT)
    def recalculate_in_prime(path: str, out_path: Optional[str] = None,
                             overwrite: bool = False) -> Recalculated:
        """Open a copy of the worksheet in Mathcad Prime and recalculate it.
        With out_path, save Prime's recalculated .mcdx there (refuses existing
        files unless overwrite=true). Includes unsaved MCP-session edits."""
        if not prime_check.prime_available():
            raise ToolError("Mathcad Prime is not available (see prime_check.py for configuration)")
        ws = _sheet(path)
        data = ws.to_bytes()
        target = None
        if out_path:
            target = _key(out_path)
            if os.path.exists(target) and not overwrite:
                raise ToolError(f"{target} already exists; pass overwrite=true")
        with tempfile.TemporaryDirectory(prefix="mcdx-recalc-") as tmp:
            src = os.path.join(tmp, "worksheet.mcdx")
            with open(src, "wb") as f:
                f.write(data)
            result = prime_check.check_in_prime(src, keep_dir=os.path.join(tmp, "prime"))
            saved_to = None
            if target and result.loaded and result.resaved_path:
                os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
                fd, tmp_out = tempfile.mkstemp(dir=os.path.dirname(target) or ".", suffix=".mcdx")
                os.close(fd)
                try:
                    umask = os.umask(0)
                    os.umask(umask)
                    os.chmod(tmp_out, 0o666 & ~umask)
                    import shutil
                    shutil.copyfile(result.resaved_path, tmp_out)
                    os.replace(tmp_out, target)
                    saved_to = target
                except BaseException:
                    if os.path.exists(tmp_out):
                        os.remove(tmp_out)
                    raise
        calculated = bool(result.loaded and result.saved and not result.error)
        return {"calculated": calculated, "error": result.error,
                "seconds": round(result.seconds, 1), "saved_to": saved_to}


def main() -> None:
    server.run("stdio")


if __name__ == "__main__":
    main()
