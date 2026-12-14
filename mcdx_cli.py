"""The ``mcdx`` command line.

    mcdx unpack  sheet.mcdx dir/          worksheet.yaml + assets/ for editing
    mcdx repack  dir/ sheet.mcdx          and back (--allow-fallback, see README)
    mcdx show    sheet.mcdx               one line per region, readable
    mcdx stats   PATH... [--json]         notation coverage over worksheets
    mcdx convert [PATH...] [--out DIR]    convert .mcdx files to XML/YAML trees
    mcdx watch   [PATH]                   watch a folder and convert saves (foreground)
    mcdx inspect FILE [--json]            regions + header/footer as text or JSON
    mcdx validate FILE... [--prime]       check worksheets can be converted/opened (alias: check)
    mcdx set-math FILE REGION EXPR        edit a math region in place (--out for a copy)
    mcdx set-text FILE REGION TEXT        edit a text region in place
    mcdx add-math FILE EXPR [--after ID]  add a math region
    mcdx move FILE REGION [--after/--before/--top/--left]  reposition/reorder a region
    mcdx diff A.mcdx B.mcdx               compare worksheet content (ignores layout/ids)
    mcdx export FILE [--pdf|--xps]        export through Mathcad Prime
    mcdx reload FILE [--force]            reload an open worksheet in Mathcad Prime
    mcdx recalc FILE [--out PATH]         recalculate in Mathcad Prime
    mcdx batch-pdf [DIR] [--out FILE]     export all worksheets to PDF and merge
"""

import argparse
import collections
import contextlib
import copy
import difflib
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from typing import Any, Dict, List, Optional

from lxml import etree

from mcdx_converter import cmd_repack, cmd_unpack
from mcdx_regions import math_from_string
from mcdx_utils import WS_NS
from mcdx_worksheet import Worksheet
from math_notation import mathml_to_string

DEFAULT_DEBOUNCE_SECONDS = 1.5


def _default_work_dir() -> str:
    return os.path.expanduser(os.environ.get("MATHCAD_WORK_DIR") or "~/Mathcad")


def _iter_mcdx(base_dir: str) -> List[str]:
    found = []
    for root, dirs, files in os.walk(base_dir):
        dirs[:] = sorted(d for d in dirs if not d.startswith("."))
        for name in sorted(files):
            if name.lower().endswith(".mcdx"):
                found.append(os.path.join(root, name))
    return found


def _sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def convert_mcdx_to_dir(mcdx_path: str, dest_dir: str) -> str:
    """Convert one .mcdx into ``dest_dir`` (worksheet.yaml, worksheet.xml,
    assets/, meta.json) atomically. Returns ``dest_dir``."""
    mcdx_path = os.path.abspath(mcdx_path)
    dest_dir = os.path.abspath(dest_dir)
    os.makedirs(os.path.dirname(dest_dir), exist_ok=True)
    tmp = tempfile.mkdtemp(prefix=".tmp-", dir=os.path.dirname(dest_dir))
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            rc = cmd_unpack(argparse.Namespace(input=mcdx_path, output=tmp))
        if rc != 0:
            raise RuntimeError(f"could not unpack {mcdx_path}")
        with zipfile.ZipFile(mcdx_path) as z, z.open("mathcad/worksheet.xml") as src, \
                open(os.path.join(tmp, "worksheet.xml"), "wb") as out:
            shutil.copyfileobj(src, out)
        meta = {
            "source": mcdx_path,
            "mtime": os.path.getmtime(mcdx_path),
            "sha256": _sha256(mcdx_path),
            "converted_at": time.time(),
        }
        with open(os.path.join(tmp, "meta.json"), "w") as f:
            json.dump(meta, f, indent=2)
        if os.path.exists(dest_dir):
            shutil.rmtree(dest_dir)
        os.replace(tmp, dest_dir)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    return dest_dir


def cmd_convert(args: argparse.Namespace) -> int:
    paths = args.paths or [_default_work_dir()]
    out_opt = os.path.abspath(os.path.expanduser(args.out)) if args.out else None
    failures = 0
    converted = 0
    results = []
    errors = []
    for raw in paths:
        path = os.path.abspath(os.path.expanduser(raw))
        if not os.path.exists(path):
            msg = f"path not found: {raw}"
            errors.append({"source": path, "error": msg})
            if not getattr(args, "json", False):
                print(f"Error: {msg}", file=sys.stderr)
            failures += 1
            continue
        if os.path.isdir(path):
            base = path
            out_dir = out_opt or os.path.join(base, ".xml")
            files = _iter_mcdx(base)
        else:
            base = os.path.dirname(path)
            out_dir = out_opt or os.path.join(base, ".xml")
            files = [path]
        for mcdx in files:
            rel = os.path.relpath(mcdx, base)
            dest = os.path.join(out_dir, os.path.splitext(rel)[0])
            try:
                convert_mcdx_to_dir(mcdx, dest)
            except Exception as e:  # noqa: BLE001
                errors.append({"source": mcdx, "error": str(e)})
                if not getattr(args, "json", False):
                    print(f"Error: {mcdx}: {e}", file=sys.stderr)
                failures += 1
                continue
            converted += 1
            results.append({"source": mcdx, "dest": dest})
            if not getattr(args, "json", False):
                print(f"converted {mcdx} -> {dest}")
    if getattr(args, "json", False):
        print(json.dumps({"converted": results, "failed": errors,
                          "converted_count": converted, "failed_count": failures},
                         ensure_ascii=False, indent=2))
    elif converted == 0 and failures == 0:
        print("No .mcdx files found.")
    return 1 if failures else 0


def cmd_watch(args: argparse.Namespace) -> int:
    try:
        import pyinotify
    except ImportError:
        print("Error: pyinotify is required for 'mcdx watch' (pip install pyinotify)", file=sys.stderr)
        return 1
    import queue
    import threading

    work_dir = os.path.abspath(os.path.expanduser(args.path or _default_work_dir()))
    if not os.path.isdir(work_dir):
        print(f"Error: directory not found: {work_dir}", file=sys.stderr)
        return 1
    out_dir = os.path.abspath(os.path.expanduser(args.out)) if args.out else os.path.join(work_dir, ".xml")

    def log(msg: str) -> None:
        print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}", flush=True)

    last_hash: Dict[str, str] = {}
    lock = threading.Lock()
    stop_event = threading.Event()
    pending: Dict[str, float] = {}
    work_q: "queue.Queue[str]" = queue.Queue()

    def convert_file(path: str) -> None:
        path = os.path.abspath(path)
        if not path.lower().endswith(".mcdx") or not os.path.isfile(path):
            return
        rel = os.path.relpath(path, work_dir)
        if any(part.startswith(".") for part in rel.split(os.sep)):
            return
        try:
            digest = _sha256(path)
        except OSError as e:
            log(f"skip {rel}: {e}")
            return
        with lock:
            if last_hash.get(path) == digest:
                log(f"unchanged, skip {rel}")
                return
        dest = os.path.join(out_dir, os.path.splitext(rel)[0])
        try:
            convert_mcdx_to_dir(path, dest)
        except Exception as e:  # noqa: BLE001
            log(f"FAILED {rel}: {e}")
            return
        with lock:
            last_hash[path] = digest
        log(f"converted {rel} -> {os.path.relpath(dest, work_dir)}")

    def worker() -> None:
        while not stop_event.is_set():
            try:
                path = work_q.get(timeout=0.5)
            except queue.Empty:
                continue
            while True:
                due = pending.get(path)
                if due is None:
                    break
                remaining = due - time.time()
                if remaining <= 0:
                    pending.pop(path, None)
                    break
                stop_event.wait(min(remaining, 0.5))
            convert_file(path)

    def submit(path: str) -> None:
        pending[path] = time.time() + args.debounce
        work_q.put(path)

    class Handler(pyinotify.ProcessEvent):
        def process_IN_CLOSE_WRITE(self, event):
            submit(event.pathname)

        def process_IN_MOVED_TO(self, event):
            submit(event.pathname)

    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    if not args.no_initial:
        for mcdx in _iter_mcdx(work_dir):
            convert_file(mcdx)

    wm = pyinotify.WatchManager()
    notifier = pyinotify.Notifier(wm, Handler())
    mask = pyinotify.IN_CLOSE_WRITE | pyinotify.IN_MOVED_TO
    wm.add_watch(work_dir, mask, rec=True, auto_add=True,
                 exclude_filter=lambda p: os.path.basename(p).startswith("."))
    log(f"watching {work_dir} (xml -> {out_dir})")
    try:
        notifier.loop()
    except KeyboardInterrupt:
        pass
    finally:
        stop_event.set()
        thread.join(timeout=2)
    return 0


def _one_line(s: str) -> str:
    return s.strip().replace("\n", " \\n ")


def format_region(region: Dict[str, Any]) -> str:
    """``[id] type: content``; nested (inline) regions are indented."""
    rtype = region["type"]
    if rtype == "math":
        content = region.get("math_string", "")
    elif rtype == "text":
        content = region.get("text", "")
    elif rtype == "plot":
        content = (region.get("description") or "").splitlines()[0] if region.get("description") else ""
    else:
        content = ""
    indent = "  " if region.get("parent_region_id") else ""
    return f"{indent}[{region['region_id']}] {rtype}: {_one_line(content)}".rstrip()


def cmd_show(args: argparse.Namespace) -> int:
    ws = Worksheet.open(args.file)
    for region in ws.regions():
        print(format_region(region))
    return 0


def _canonical(elem: etree._Element) -> bytes:
    return etree.tostring(copy.deepcopy(elem), method="c14n", exclusive=True)


def _find_mcdx(paths: List[str]) -> List[str]:
    found = []
    for path in paths:
        if os.path.isdir(path):
            for root, _dirs, files in os.walk(path):
                found += [os.path.join(root, f) for f in sorted(files) if f.lower().endswith(".mcdx")]
        else:
            found.append(path)
    return found


def coverage(paths: List[str]) -> Dict[str, Any]:
    """Notation coverage: which math regions survive MathML -> text -> MathML.

    A region round-trips when the rebuilt MathML (with identifier labels
    carried over, as repack does) is exactly the original XML. For the
    others, ``unsupported_tags`` counts the MathML tags whose number differs
    between original and rebuilt, which points at the construct to implement.
    """
    report: Dict[str, Any] = {"files": 0, "math_regions": 0, "roundtrip": 0, "failures": [],
                              "unsupported_tags": {}, "errors": []}
    tags: collections.Counter = collections.Counter()
    for path in _find_mcdx(paths):
        try:
            with zipfile.ZipFile(path) as z:
                root = etree.fromstring(z.read("mathcad/worksheet.xml"))
        except (OSError, KeyError, zipfile.BadZipFile, etree.XMLSyntaxError) as e:
            report["errors"].append({"file": path, "error": str(e)})
            continue
        report["files"] += 1
        for region in root.iter(f"{{{WS_NS}}}region"):
            math = region.find(f"{{{WS_NS}}}math")
            if math is None or not len(math):
                continue
            report["math_regions"] += 1
            original = math[0]
            text = ""
            try:
                text = mathml_to_string(original)
                rebuilt = math_from_string(text, etree.QName(original).localname, original)
            except Exception as e:  # noqa: BLE001 - any failure is a coverage gap
                reason, rebuilt = f"{type(e).__name__}: {e}", None
            else:
                if _canonical(rebuilt) == _canonical(original):
                    report["roundtrip"] += 1
                    continue
                reason = "rebuilt MathML differs"
            orig_tags = collections.Counter(etree.QName(e).localname for e in original.iter())
            new_tags = collections.Counter(
                etree.QName(e).localname for e in rebuilt.iter()) if rebuilt is not None else collections.Counter()
            diff = sorted(t for t in orig_tags if orig_tags[t] != new_tags.get(t, 0))
            tags.update(diff)
            if diff:
                reason += f" (tags: {', '.join(diff)})"
            report["failures"].append({"file": path, "region_id": region.get("region-id"),
                                       "math_string": text, "reason": reason})
    report["unsupported_tags"] = dict(tags.most_common())
    return report


def cmd_stats(args: argparse.Namespace) -> int:
    report = coverage(args.paths)
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        total, ok = report["math_regions"], report["roundtrip"]
        pct = f" ({100 * ok / total:.0f}%)" if total else ""
        print(f"{report['files']} file(s), {ok}/{total} math regions round-trip{pct}")
        if report["unsupported_tags"]:
            print("Tags involved in failures:")
            for tag, n in report["unsupported_tags"].items():
                print(f"  {tag:20} {n}")
        if report["failures"]:
            print("Failing regions:")
            for f in report["failures"]:
                print(f"  {f['file']} [{f['region_id']}] {f['math_string']}  -- {f['reason']}")
        for err in report["errors"]:
            print(f"  could not read {err['file']}: {err['error']}")
    if getattr(args, "fail_on_gaps", False) and (report["failures"] or report["errors"]):
        return 1
    return 0


def cmd_inspect(args: argparse.Namespace) -> int:
    ws = Worksheet.open(args.file)
    regions = ws.regions()
    header = ws.header_regions()
    footer = ws.footer_regions()
    if args.json:
        print(json.dumps({"path": os.path.abspath(args.file), "regions": regions,
                          "header": header, "footer": footer},
                         ensure_ascii=False, indent=2))
        return 0
    for region in regions:
        print(format_region(region))
    for h in header:
        print(f"header [{h['region_id']}]: {_one_line(h['text'])}")
    for f in footer:
        print(f"footer [{f['region_id']}]: {_one_line(f['text'])}")
    return 0


def _save_ws(ws: Worksheet, source: str, out: Optional[str]) -> str:
    if out:
        target = os.path.abspath(os.path.expanduser(out))
        ws.save(target, overwrite=True)
    else:
        target = os.path.abspath(os.path.expanduser(source))
        ws.save(target, overwrite=True)
    return target


def cmd_set_math(args: argparse.Namespace) -> int:
    ws = Worksheet.open(args.file)
    ws.set_math(args.region, args.math)
    target = _save_ws(ws, args.file, args.out)
    print(f"updated math region {args.region} in {target}")
    return 0


def cmd_set_text(args: argparse.Namespace) -> int:
    ws = Worksheet.open(args.file)
    ws.set_text(args.region, args.text)
    target = _save_ws(ws, args.file, args.out)
    print(f"updated text region {args.region} in {target}")
    return 0


def cmd_add_math(args: argparse.Namespace) -> int:
    ws = Worksheet.open(args.file)
    rid = ws.add_math(args.math, args.after)
    target = _save_ws(ws, args.file, args.out)
    print(f"added math region {rid} in {target}")
    return 0


def cmd_move(args: argparse.Namespace) -> int:
    ws = Worksheet.open(args.file)
    ws.move(args.region, after=args.after, before=args.before, top=args.top, left=args.left)
    target = _save_ws(ws, args.file, args.out)
    print(f"moved region {args.region} in {target}")
    return 0


def _diff_lines(path: str) -> List[str]:
    ws = Worksheet.open(path)
    lines = []
    for r in ws.regions():
        indent = "  " if r.get("parent_region_id") else ""
        if r["type"] == "math":
            content = r.get("math_string", "")
        elif r["type"] == "text":
            content = r.get("text", "")
        elif r["type"] == "plot":
            content = (r.get("description") or "").splitlines()[0] if r.get("description") else ""
        else:
            content = ""
        lines.append(f"{indent}{r['type']}: {_one_line(content)}")
    for part, regs in (("header", ws.header_regions()), ("footer", ws.footer_regions())):
        for rr in regs:
            lines.append(f"{part}: {_one_line(rr['text'])}")
    return lines


def cmd_diff(args: argparse.Namespace) -> int:
    a, b = _diff_lines(args.a), _diff_lines(args.b)
    diff = list(difflib.unified_diff(a, b, fromfile=args.a, tofile=args.b, lineterm=""))
    if diff:
        print("\n".join(diff))
        return 1
    return 0


def _prime_module():
    import prime_check
    return prime_check


def _xps_to_pdf(xps: str, out: str) -> None:
    try:
        import pymupdf
    except ModuleNotFoundError:
        repo = os.path.dirname(os.path.abspath(__file__))
        sys.path.insert(0, os.path.join(repo, ".pylibs"))
        try:
            import pymupdf
        except ModuleNotFoundError:
            raise RuntimeError(
                "PyMuPDF not installed (python3 -m pip install --target .pylibs pymupdf)"
            ) from None
    doc = pymupdf.open(xps)
    try:
        doc.save(out, garbage=3, deflate=True)
    finally:
        doc.close()


def _prime_ready(prime_check) -> bool:
    if not prime_check.prime_available():
        print("Error: Mathcad Prime is not available (set MCDX_WINE, WINEPREFIX, MCDX_PRIME_DIR)",
              file=sys.stderr)
        return False
    return True


def cmd_validate(args: argparse.Namespace) -> int:
    files = _find_mcdx(args.paths)
    report = coverage(args.paths)
    errors = {e["file"]: e["error"] for e in report["errors"]}
    failures = collections.defaultdict(list)
    for f in report["failures"]:
        failures[f["file"]].append(f)
    bad = 0
    for path in files:
        if path in errors:
            print(f"FAIL {path}: {errors[path]}")
            bad += 1
            continue
        if failures.get(path):
            print(f"FAIL {path}: {len(failures[path])} math region(s) do not round-trip")
            for f in failures[path]:
                print(f"  [{f['region_id']}] {f['math_string']} -- {f['reason']}")
            bad += 1
            continue
        if args.prime:
            prime_check = _prime_module()
            if not _prime_ready(prime_check):
                return 1
            with tempfile.TemporaryDirectory(prefix="mcdx-validate-") as tmp:
                result = prime_check.check_in_prime(path, keep_dir=os.path.join(tmp, "prime"))
                if not result.loaded or not result.saved or result.error:
                    print(f"FAIL {path}: Mathcad Prime: {result.error or result.stage}")
                    bad += 1
                    continue
                changed = []
                try:
                    ours = [r.get("math_string", "") for r in Worksheet.open(path).regions()
                            if r["type"] == "math"]
                    theirs = [r.get("math_string", "") for r in Worksheet.open(result.resaved_path).regions()
                              if r["type"] == "math"]
                    if len(ours) != len(theirs):
                        changed.append(f"region count {len(ours)} -> {len(theirs)}")
                    else:
                        changed = [f"#{i}: {a!r} -> {b!r}" for i, (a, b) in enumerate(zip(ours, theirs), 1)
                                   if a != b]
                except Exception as e:  # noqa: BLE001
                    changed = [f"could not compare re-saved file: {e}"]
                if changed:
                    print(f"FAIL {path}: Prime re-encoded content:")
                    for c in changed[:10]:
                        print(f"  {c}")
                    bad += 1
                    continue
        print(f"OK   {path}")
    if not files:
        print("No .mcdx files found.")
        return 1
    return 1 if bad else 0


def cmd_export(args: argparse.Namespace) -> int:
    prime_check = _prime_module()
    if not _prime_ready(prime_check):
        return 1
    source = os.path.abspath(os.path.expanduser(args.file))
    fmt = args.format
    target = (os.path.abspath(os.path.expanduser(args.out)) if args.out
              else os.path.splitext(source)[0] + "." + fmt)
    if os.path.exists(target) and not args.overwrite:
        print(f"Error: {target} already exists (use --overwrite)", file=sys.stderr)
        return 1
    os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="mcdx-export-") as tmp:
        xps = target if fmt == "xps" else os.path.join(tmp, "out.xps")
        result = prime_check.export_in_prime(source, xps)
        if not result.loaded or not result.saved or result.error or not os.path.exists(xps):
            print(f"Error: Mathcad export failed: {result.error or result.stage}", file=sys.stderr)
            return 1
        if fmt == "pdf":
            fd, tmp_out = tempfile.mkstemp(dir=os.path.dirname(target) or ".", suffix=".pdf")
            os.close(fd)
            try:
                umask = os.umask(0)
                os.umask(umask)
                os.chmod(tmp_out, 0o666 & ~umask)
                _xps_to_pdf(xps, tmp_out)
                os.replace(tmp_out, target)
            except BaseException:
                if os.path.exists(tmp_out):
                    os.remove(tmp_out)
                raise
    print(f"exported {source} -> {target}")
    return 0


def cmd_reload(args: argparse.Namespace) -> int:
    prime_check = _prime_module()
    if not _prime_ready(prime_check):
        return 1
    source = os.path.abspath(os.path.expanduser(args.file))
    result = prime_check.reload_in_prime(source, force=args.force)
    if result.error or not result.reloaded:
        print(f"Error: {result.error or result.stage}", file=sys.stderr)
        return 1
    print(f"reloaded {source}"
          + (f" (was open, modified={result.modified})" if result.was_open else ""))
    return 0


def cmd_recalc(args: argparse.Namespace) -> int:
    prime_check = _prime_module()
    if not _prime_ready(prime_check):
        return 1
    source = os.path.abspath(os.path.expanduser(args.file))
    target = os.path.abspath(os.path.expanduser(args.out)) if args.out else None
    if target and os.path.exists(target) and not args.overwrite:
        print(f"Error: {target} already exists (use --overwrite)", file=sys.stderr)
        return 1
    with tempfile.TemporaryDirectory(prefix="mcdx-recalc-") as tmp:
        result = prime_check.check_in_prime(source, keep_dir=os.path.join(tmp, "prime"))
        if not result.loaded or not result.saved or result.error:
            print(f"Error: Mathcad recalculation failed: {result.error or result.stage}", file=sys.stderr)
            return 1
        if target:
            os.makedirs(os.path.dirname(target) or ".", exist_ok=True)
            fd, tmp_out = tempfile.mkstemp(dir=os.path.dirname(target) or ".", suffix=".mcdx")
            os.close(fd)
            try:
                umask = os.umask(0)
                os.umask(umask)
                os.chmod(tmp_out, 0o666 & ~umask)
                shutil.copyfile(result.resaved_path, tmp_out)
                os.replace(tmp_out, target)
            except BaseException:
                if os.path.exists(tmp_out):
                    os.remove(tmp_out)
                raise
            print(f"recalculated {source} -> {target}")
        else:
            print(f"recalculated {source}")
    return 0


def cmd_batch_pdf(args: argparse.Namespace) -> int:
    script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "hooks", "mathcad-final")
    if not os.path.isfile(script):
        print(f"Error: hooks/mathcad-final not found at {script}", file=sys.stderr)
        return 1
    work_dir = os.path.abspath(os.path.expanduser(args.path or _default_work_dir()))
    cmd = [script, "--order", args.order]
    if args.out:
        cmd += ["--out", args.out]
    if args.only:
        cmd += ["--only", args.only]
    if args.force:
        cmd.append("--force")
    if args.no_convert:
        cmd.append("--no-convert")
    if args.no_merge:
        cmd.append("--no-merge")
    env = dict(os.environ)
    env["MATHCAD_WORK_DIR"] = work_dir
    return subprocess.run(cmd, env=env).returncode


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="mcdx", description="Read and edit Mathcad Prime .mcdx worksheets as text")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("unpack", help="unpack .mcdx into worksheet.yaml + assets/")
    p.add_argument("input", help="input .mcdx file")
    p.add_argument("output", help="output directory")
    p.set_defaults(func=cmd_unpack)

    p = sub.add_parser("repack", help="repack an unpacked directory into .mcdx")
    p.add_argument("input", help="directory containing worksheet.yaml and assets/")
    p.add_argument("output", help="output .mcdx file")
    p.add_argument("--allow-fallback", action="store_true",
                   help="if an edited math string cannot be parsed, keep the region's original math "
                        "(with a warning) instead of failing")
    p.set_defaults(func=cmd_repack)

    p = sub.add_parser("show", help="print a worksheet as text, one line per region")
    p.add_argument("file", help=".mcdx file")
    p.set_defaults(func=cmd_show)

    p = sub.add_parser("stats", help="notation coverage report over .mcdx files or directories")
    p.add_argument("paths", nargs="+", help=".mcdx files or directories (searched recursively)")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.add_argument("--fail-on-gaps", action="store_true",
                   help="exit with status 1 if any region fails round-trip or a file cannot be read")
    p.set_defaults(func=cmd_stats)

    p = sub.add_parser("convert", help="convert .mcdx files to worksheet.yaml + worksheet.xml trees")
    p.add_argument("paths", nargs="*",
                   help=".mcdx files or directories (default: $MATHCAD_WORK_DIR or ~/Mathcad)")
    p.add_argument("--out", help="output directory (default: <input dir>/.xml)")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p.set_defaults(func=cmd_convert)

    p = sub.add_parser("watch", help="watch a folder and convert saved .mcdx files to XML/YAML (foreground)")
    p.add_argument("path", nargs="?", help="directory to watch (default: $MATHCAD_WORK_DIR or ~/Mathcad)")
    p.add_argument("--out", help="output directory (default: <path>/.xml)")
    p.add_argument("--debounce", type=float, default=DEFAULT_DEBOUNCE_SECONDS,
                   help=f"seconds to wait after a write before converting (default {DEFAULT_DEBOUNCE_SECONDS})")
    p.add_argument("--no-initial", action="store_true", help="do not convert existing files at startup")
    p.set_defaults(func=cmd_watch)

    p = sub.add_parser("inspect", help="show all regions plus header/footer text (JSON with --json)")
    p.add_argument("file", help=".mcdx file")
    p.add_argument("--json", action="store_true", help="machine-readable JSON output")
    p.set_defaults(func=cmd_inspect)

    p = sub.add_parser("validate", aliases=["check"],
                       help="validate worksheets: readable, math round-trips, optional Prime check")
    p.add_argument("paths", nargs="+", help=".mcdx files or directories (searched recursively)")
    p.add_argument("--prime", action="store_true", help="also open and verify in Mathcad Prime")
    p.set_defaults(func=cmd_validate)

    def add_out(parser):
        parser.add_argument("--out", help="write to this file instead of editing in place")

    p = sub.add_parser("set-math", help="replace a math region's expression in place")
    p.add_argument("file", help=".mcdx file")
    p.add_argument("region", help="math region id")
    p.add_argument("math", help="new expression in text notation")
    add_out(p)
    p.set_defaults(func=cmd_set_math)

    p = sub.add_parser("set-text", help="replace a text region's text in place")
    p.add_argument("file", help=".mcdx file")
    p.add_argument("region", help="text region id")
    p.add_argument("text", help="new text")
    add_out(p)
    p.set_defaults(func=cmd_set_text)

    p = sub.add_parser("add-math", help="add a math region (after another region or at the end)")
    p.add_argument("file", help=".mcdx file")
    p.add_argument("math", help="expression in text notation")
    p.add_argument("--after", help="insert below this region id")
    add_out(p)
    p.set_defaults(func=cmd_add_math)

    p = sub.add_parser("move", help="move/reorder a region (order and/or position)")
    p.add_argument("file", help=".mcdx file")
    p.add_argument("region", help="region id")
    p.add_argument("--after", help="move after this region (document order)")
    p.add_argument("--before", help="move before this region (document order)")
    p.add_argument("--top", type=float, help="layout top position (1/96 inch units)")
    p.add_argument("--left", type=float, help="layout left position (1/96 inch units)")
    add_out(p)
    p.set_defaults(func=cmd_move)

    p = sub.add_parser("diff", help="compare two worksheets by content (ignores layout and region ids)")
    p.add_argument("a", help="first .mcdx file")
    p.add_argument("b", help="second .mcdx file")
    p.set_defaults(func=cmd_diff)

    p = sub.add_parser("export", help="export a worksheet to PDF/XPS through Mathcad Prime")
    p.add_argument("file", help=".mcdx file")
    fmt = p.add_mutually_exclusive_group()
    fmt.add_argument("--pdf", dest="format", action="store_const", const="pdf", help="export PDF (default)")
    fmt.add_argument("--xps", dest="format", action="store_const", const="xps", help="export XPS")
    p.add_argument("--out", help="output file (default: next to input with .pdf/.xps)")
    p.add_argument("--overwrite", action="store_true", help="replace an existing output file")
    p.set_defaults(func=cmd_export, format="pdf")

    p = sub.add_parser("reload", help="reload an open worksheet from disk in Mathcad Prime")
    p.add_argument("file", help=".mcdx file")
    p.add_argument("--force", action="store_true", help="discard unsaved changes in Mathcad Prime")
    p.set_defaults(func=cmd_reload)

    p = sub.add_parser("recalc", help="recalculate a worksheet in Mathcad Prime")
    p.add_argument("file", help=".mcdx file")
    p.add_argument("--out", help="save Prime's recalculated .mcdx here")
    p.add_argument("--overwrite", action="store_true", help="replace an existing output file")
    p.set_defaults(func=cmd_recalc)

    p = sub.add_parser("batch-pdf", help="export all worksheets in a folder to PDF and merge them")
    p.add_argument("path", nargs="?", help="worksheet folder (default: $MATHCAD_WORK_DIR or ~/Mathcad)")
    p.add_argument("--out", help="output path for the merged PDF")
    p.add_argument("--order", choices=["name", "mtime"], default="name", help="merge order (default: name)")
    p.add_argument("--only", help="only include files matching this glob")
    p.add_argument("--force", action="store_true", help="re-export even if PDFs are newer than .mcdx")
    p.add_argument("--no-convert", action="store_true", help="only merge existing PDFs")
    p.add_argument("--no-merge", action="store_true", help="only export PDFs, do not merge")
    p.set_defaults(func=cmd_batch_pdf)
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except (OSError, ValueError, KeyError) as e:
        message = e.args[0] if isinstance(e, KeyError) and e.args else e
        print(f"Error: {message}", file=sys.stderr)
        return 1


def main_entry() -> None:
    """Console-script entry point."""
    sys.exit(main())


if __name__ == "__main__":
    main_entry()
