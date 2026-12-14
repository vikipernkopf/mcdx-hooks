#!/usr/bin/env python3
"""Watch a folder for saved Mathcad .mcdx files and convert them to XML/YAML.

Every time a .mcdx file is closed after being written (i.e. saved from
Mathcad), it is unpacked with MCXD-Converter into

    <work-dir>/.xml/<relative path without .mcdx>/
        worksheet.yaml   editable/readable representation
        worksheet.xml    raw Mathcad worksheet XML
        assets/          the rest of the .mcdx package
        meta.json        source file, mtime, hash, conversion time

The conversion is debounced so a burst of writes from one save produces a
single conversion, and it is skipped when the file content did not change.

Run as a daemon (default), or one-shot:
    mcdx_watch.py --all            convert every existing .mcdx and exit
    mcdx_watch.py --convert FILE   convert a single file and exit
"""

import argparse
import hashlib
import json
import os
import queue
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import zipfile

import pyinotify

DEFAULT_WORK_DIR = os.path.expanduser("~/Mathcad")
DEFAULT_CONVERTER = os.path.expanduser("~/Apps/MCXD-Converter")
DEBOUNCE_SECONDS = 1.5
CONVERT_TIMEOUT = 300


def log(msg):
    print(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}", flush=True)


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def is_hidden(rel_path):
    return any(part.startswith(".") for part in rel_path.split(os.sep))


class Converter:
    def __init__(self, work_dir, converter_dir):
        self.work_dir = os.path.abspath(work_dir)
        self.converter_dir = os.path.abspath(converter_dir)
        self.xml_dir = os.path.join(self.work_dir, ".xml")
        self._last_hash = {}
        self._lock = threading.Lock()

    def convert(self, path):
        path = os.path.abspath(path)
        if not path.lower().endswith(".mcdx") or not os.path.isfile(path):
            return
        rel = os.path.relpath(path, self.work_dir)
        if is_hidden(rel):
            return
        try:
            digest = sha256(path)
        except OSError as e:
            log(f"skip {rel}: {e}")
            return
        with self._lock:
            if self._last_hash.get(path) == digest:
                log(f"unchanged, skip {rel}")
                return
        dest = os.path.join(self.xml_dir, os.path.splitext(rel)[0])
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        tmp = tempfile.mkdtemp(prefix=".tmp-", dir=os.path.dirname(dest))
        try:
            proc = subprocess.run(
                [sys.executable, os.path.join(self.converter_dir, "mcdx_converter.py"),
                 "unpack", path, tmp],
                cwd=self.converter_dir, capture_output=True, text=True,
                timeout=CONVERT_TIMEOUT,
            )
            if proc.returncode != 0:
                raise RuntimeError(proc.stderr.strip() or proc.stdout.strip() or
                                   f"converter exited {proc.returncode}")
            with zipfile.ZipFile(path) as z:
                with z.open("mathcad/worksheet.xml") as src, \
                        open(os.path.join(tmp, "worksheet.xml"), "wb") as out:
                    shutil.copyfileobj(src, out)
            meta = {
                "source": path,
                "mtime": os.path.getmtime(path),
                "sha256": digest,
                "converted_at": time.time(),
            }
            with open(os.path.join(tmp, "meta.json"), "w") as f:
                json.dump(meta, f, indent=2)
            if os.path.exists(dest):
                shutil.rmtree(dest)
            os.replace(tmp, dest)
            with self._lock:
                self._last_hash[path] = digest
            log(f"converted {rel} -> {os.path.relpath(dest, self.work_dir)}")
        except Exception as e:
            log(f"FAILED {rel}: {e}")
            shutil.rmtree(tmp, ignore_errors=True)


class DebouncedWorker(threading.Thread):
    def __init__(self, converter, stop_event):
        super().__init__(daemon=True)
        self.converter = converter
        self.stop_event = stop_event
        self.q = queue.Queue()
        self.pending = {}

    def submit(self, path):
        self.pending[path] = time.time() + DEBOUNCE_SECONDS
        self.q.put(path)

    def run(self):
        while not self.stop_event.is_set():
            try:
                path = self.q.get(timeout=0.5)
            except queue.Empty:
                continue
            while True:
                due = self.pending.get(path)
                if due is None:
                    break
                remaining = due - time.time()
                if remaining <= 0:
                    self.pending.pop(path, None)
                    break
                self.stop_event.wait(min(remaining, 0.5))
            self.converter.convert(path)


class EventHandler(pyinotify.ProcessEvent):
    def __init__(self, worker):
        self.worker = worker

    def process_IN_CLOSE_WRITE(self, event):
        self.worker.submit(event.pathname)

    def process_IN_MOVED_TO(self, event):
        self.worker.submit(event.pathname)


def existing_mcdx(work_dir):
    for root, dirs, files in os.walk(work_dir):
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        for name in files:
            if name.lower().endswith(".mcdx"):
                yield os.path.join(root, name)


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--work-dir", default=os.environ.get("MATHCAD_WORK_DIR", DEFAULT_WORK_DIR))
    ap.add_argument("--converter", default=os.environ.get("MATHCAD_CONVERTER", DEFAULT_CONVERTER))
    ap.add_argument("--all", action="store_true", help="convert every existing .mcdx and exit")
    ap.add_argument("--convert", metavar="FILE", help="convert one .mcdx and exit")
    ap.add_argument("--no-initial", action="store_true",
                    help="do not convert existing files when the daemon starts")
    args = ap.parse_args()

    work_dir = os.path.abspath(os.path.expanduser(args.work_dir))
    converter_dir = os.path.abspath(os.path.expanduser(args.converter))
    if not os.path.isdir(work_dir):
        sys.exit(f"work dir does not exist: {work_dir}")
    if not os.path.isfile(os.path.join(converter_dir, "mcdx_converter.py")):
        sys.exit(f"MCXD-Converter not found in: {converter_dir}")

    converter = Converter(work_dir, converter_dir)

    if args.convert:
        converter.convert(args.convert)
        return
    if args.all:
        for path in existing_mcdx(work_dir):
            converter.convert(path)
        return

    stop_event = threading.Event()
    worker = DebouncedWorker(converter, stop_event)
    worker.start()
    if not args.no_initial:
        for path in existing_mcdx(work_dir):
            worker.submit(path)

    wm = pyinotify.WatchManager()
    notifier = pyinotify.Notifier(wm, EventHandler(worker))
    mask = pyinotify.IN_CLOSE_WRITE | pyinotify.IN_MOVED_TO
    wm.add_watch(work_dir, mask, rec=True, auto_add=True,
                 exclude_filter=lambda p: os.path.basename(p).startswith("."))
    log(f"watching {work_dir} (xml -> {converter.xml_dir})")
    try:
        notifier.loop()
    except KeyboardInterrupt:
        pass
    finally:
        stop_event.set()


if __name__ == "__main__":
    main()
