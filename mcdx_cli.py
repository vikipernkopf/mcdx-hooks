"""The ``mcdx`` command line.

    mcdx unpack  sheet.mcdx dir/          worksheet.yaml + assets/ for editing
    mcdx repack  dir/ sheet.mcdx          and back (--allow-fallback, see README)
    mcdx show    sheet.mcdx               one line per region, readable
    mcdx stats   PATH... [--json]         notation coverage over worksheets
    mcdx convert [PATH...] [--out DIR]    convert .mcdx files to XML/YAML trees
    mcdx watch   [PATH]                   watch a folder and convert saves (foreground)
"""

import argparse
import collections
import contextlib
import copy
import hashlib
import io
import json
import os
import shutil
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
    for raw in paths:
        path = os.path.abspath(os.path.expanduser(raw))
        if not os.path.exists(path):
            print(f"Error: path not found: {raw}", file=sys.stderr)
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
                print(f"Error: {mcdx}: {e}", file=sys.stderr)
                failures += 1
                continue
            converted += 1
            print(f"converted {mcdx} -> {dest}")
    if converted == 0 and failures == 0:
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
        return 0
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
    return 0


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
    p.set_defaults(func=cmd_stats)

    p = sub.add_parser("convert", help="convert .mcdx files to worksheet.yaml + worksheet.xml trees")
    p.add_argument("paths", nargs="*",
                   help=".mcdx files or directories (default: $MATHCAD_WORK_DIR or ~/Mathcad)")
    p.add_argument("--out", help="output directory (default: <input dir>/.xml)")
    p.set_defaults(func=cmd_convert)

    p = sub.add_parser("watch", help="watch a folder and convert saved .mcdx files to XML/YAML (foreground)")
    p.add_argument("path", nargs="?", help="directory to watch (default: $MATHCAD_WORK_DIR or ~/Mathcad)")
    p.add_argument("--out", help="output directory (default: <path>/.xml)")
    p.add_argument("--debounce", type=float, default=DEFAULT_DEBOUNCE_SECONDS,
                   help=f"seconds to wait after a write before converting (default {DEFAULT_DEBOUNCE_SECONDS})")
    p.add_argument("--no-initial", action="store_true", help="do not convert existing files at startup")
    p.set_defaults(func=cmd_watch)
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except (OSError, ValueError) as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1


def main_entry() -> None:
    """Console-script entry point."""
    sys.exit(main())


if __name__ == "__main__":
    main_entry()
