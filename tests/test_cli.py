"""Tests for the mcdx command line (mcdx_cli)."""

import json
import shutil
import zipfile

from lxml import etree

from conftest import SAMPLE
from mcdx_cli import coverage, main
from mcdx_utils import MATH_NS, WS_NS
from mcdx_worksheet import Worksheet


def test_show_lists_all_regions(capsys):
    assert main(["show", SAMPLE]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 27
    ws = Worksheet.open(SAMPLE)
    assert f"[11] math: {ws.region('11')['math_string']}" in lines
    assert "[0] text: 5.57" in lines
    assert f"  [15] math: {ws.region('15')['math_string']}" in lines  # nested: indented


def _with_unknown_construct(tmp_path):
    """The sample with region 11's math replaced by an operator the notation
    doesn't know, so coverage has a guaranteed failure."""
    out = tmp_path / "unknown.mcdx"
    with zipfile.ZipFile(SAMPLE) as src, zipfile.ZipFile(out, "w") as dst:
        for info in src.infolist():
            data = src.read(info.filename)
            if info.filename == "mathcad/worksheet.xml":
                root = etree.fromstring(data)
                math = next(r for r in root.iter(f"{{{WS_NS}}}region") if r.get("region-id") == "11")[0]
                math.remove(math[0])
                math.append(etree.fromstring(
                    f'<ml:apply xmlns:ml="{MATH_NS}"><ml:frobnicate/><ml:real>1</ml:real></ml:apply>'))
                data = etree.tostring(root)
            dst.writestr(info, data)
    return str(out)


def test_stats_counts_sample():
    report = coverage([SAMPLE])
    assert report["files"] == 1
    assert report["math_regions"] == 15
    assert report["roundtrip"] + len(report["failures"]) == 15


def test_stats_reports_failures(tmp_path):
    report = coverage([_with_unknown_construct(tmp_path)])
    failure = next(f for f in report["failures"] if f["region_id"] == "11")
    assert {"file", "region_id", "math_string", "reason"} <= set(failure)
    assert report["unsupported_tags"]["frobnicate"] == 1


def test_stats_json_is_valid_json(capsys):
    assert main(["stats", "--json", SAMPLE]) == 0
    assert json.loads(capsys.readouterr().out)["math_regions"] == 15


def test_stats_text_summary(capsys):
    assert main(["stats", SAMPLE]) == 0
    assert "/15 math regions round-trip" in capsys.readouterr().out


def test_unpack_repack_via_cli(tmp_path):
    out_dir = tmp_path / "u"
    assert main(["unpack", SAMPLE, str(out_dir)]) == 0
    assert main(["repack", str(out_dir), str(tmp_path / "r.mcdx")]) == 0
    assert (tmp_path / "r.mcdx").read_bytes()[:2] == b"PK"


def test_cli_bad_file_exits_1(tmp_path, capsys):
    bad = tmp_path / "bad.mcdx"
    bad.write_text("nope")
    assert main(["show", str(bad)]) == 1
    assert "not a Mathcad Prime" in capsys.readouterr().err
    assert main(["show", str(tmp_path / "missing.mcdx")]) == 1


def test_convert_directory_creates_xml_tree(tmp_path, capsys):
    import json

    work = tmp_path / "work"
    (work / "sub").mkdir(parents=True)
    shutil.copyfile(SAMPLE, work / "a.mcdx")
    shutil.copyfile(SAMPLE, work / "sub" / "b.mcdx")
    assert main(["convert", str(work)]) == 0
    capsys.readouterr()
    out = work / ".xml"
    for rel in ("a", "sub/b"):
        dest = out / rel
        assert (dest / "worksheet.yaml").is_file()
        assert (dest / "worksheet.xml").is_file()
        assert (dest / "assets" / "mathcad" / "worksheet.xml").is_file()
        meta = json.loads((dest / "meta.json").read_text())
        assert meta["source"].endswith(".mcdx")
        assert len(meta["sha256"]) == 64


def test_convert_file_with_out(tmp_path, capsys):
    out = tmp_path / "out"
    assert main(["convert", SAMPLE, "--out", str(out)]) == 0
    assert (out / "5.57" / "worksheet.yaml").is_file()
    assert main(["convert", str(tmp_path / "missing")]) == 1


def test_convert_json_output(tmp_path, capsys):
    work = tmp_path / "work"
    work.mkdir()
    shutil.copyfile(SAMPLE, work / "a.mcdx")
    assert main(["convert", str(work), "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["converted_count"] == 1
    assert data["failed_count"] == 0
    assert data["converted"][0]["dest"].endswith(".xml/a")


def test_inspect_json(capsys):
    assert main(["inspect", SAMPLE, "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert len(data["regions"]) == 27
    assert data["header"] and data["footer"]
    assert data["regions"][0]["type"] == "text"


def test_validate_ok_and_fail(tmp_path, capsys):
    assert main(["validate", SAMPLE]) == 0
    assert "OK" in capsys.readouterr().out
    bad = _with_unknown_construct(tmp_path)
    assert main(["check", bad]) == 1
    assert "FAIL" in capsys.readouterr().out
    missing = tmp_path / "missing.mcdx"
    assert main(["validate", str(missing)]) == 1


def test_stats_fail_on_gaps(tmp_path, capsys):
    assert main(["stats", "--fail-on-gaps", SAMPLE]) == 0
    capsys.readouterr()
    bad = _with_unknown_construct(tmp_path)
    assert main(["stats", "--fail-on-gaps", bad]) == 1


def _copy_sample(tmp_path):
    path = tmp_path / "edit.mcdx"
    shutil.copyfile(SAMPLE, path)
    return path


def test_set_math_and_set_text(tmp_path, capsys):
    path = _copy_sample(tmp_path)
    assert main(["set-math", str(path), "11", "N := [[1], [2]]"]) == 0
    assert Worksheet.open(str(path)).region("11")["math_string"] == "N := [[1], [2]]"
    assert main(["set-text", str(path), "0", "Changed"]) == 0
    assert Worksheet.open(str(path)).region("0")["text"] == "Changed"
    out = tmp_path / "copy.mcdx"
    assert main(["set-text", str(path), "0", "Copy", "--out", str(out)]) == 0
    assert Worksheet.open(str(out)).region("0")["text"] == "Copy"
    assert Worksheet.open(str(path)).region("0")["text"] == "Changed"


def test_add_math_and_move(tmp_path, capsys):
    path = _copy_sample(tmp_path)
    assert main(["add-math", str(path), "z := 5", "--after", "11"]) == 0
    out = capsys.readouterr().out
    assert "added math region" in out
    ws = Worksheet.open(str(path))
    new = next(r for r in ws.regions() if r["type"] == "math" and r.get("math_string") == "z := 5")
    assert main(["move", str(path), new["region_id"], "--top", "250", "--left", "40"]) == 0
    assert float(Worksheet.open(str(path)).region(new["region_id"])["attributes"]["top"]) == 250


def test_diff_same_and_changed(tmp_path, capsys):
    copy = _copy_sample(tmp_path)
    assert main(["diff", SAMPLE, str(copy)]) == 0
    assert main(["set-math", str(copy), "11", "N := [[9], [9]]"]) == 0
    capsys.readouterr()
    assert main(["diff", SAMPLE, str(copy)]) == 1
    out = capsys.readouterr().out
    assert "-math: N := [[33.18], [0]]" in out
    assert "+math: N := [[9], [9]]" in out


def test_prime_commands_report_unavailable(monkeypatch, capsys):
    class Stub:
        @staticmethod
        def prime_available():
            return False

    monkeypatch.setattr("mcdx_cli._prime_module", lambda: Stub)
    assert main(["export", SAMPLE]) == 1
    assert main(["reload", SAMPLE]) == 1
    assert main(["recalc", SAMPLE]) == 1
    assert "Mathcad Prime is not available" in capsys.readouterr().err


def test_batch_pdf_delegates_to_hook(tmp_path, monkeypatch):
    calls = {}

    def fake_run(cmd, env=None):
        class R:
            returncode = 0
        calls["cmd"] = cmd
        calls["env"] = env
        return R()

    monkeypatch.setattr("mcdx_cli.subprocess.run", fake_run)
    work = tmp_path / "work"
    work.mkdir()
    out = tmp_path / "out.pdf"
    assert main(["batch-pdf", str(work), "--out", str(out), "--order", "mtime",
                 "--only", "ch*", "--force", "--no-merge"]) == 0
    assert calls["env"]["MATHCAD_WORK_DIR"] == str(work)
    cmd = calls["cmd"]
    assert cmd[0].endswith("hooks/mathcad-final")
    for flag in ("--out", str(out), "--order", "mtime", "--only", "ch*", "--force", "--no-merge"):
        assert flag in cmd
