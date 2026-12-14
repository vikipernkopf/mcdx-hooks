"""Tests for the Worksheet core API (mcdx_worksheet)."""

import zipfile

import pytest
from lxml import etree

from conftest import SAMPLE, canonical, read_zip, regions_by_id
from mcdx_regions import RepackError
from mcdx_utils import MATH_NS, WS_NS, parse_xml
from mcdx_worksheet import Worksheet

WORKSHEET = "mathcad/worksheet.xml"
F_DEF = "f(x) := 1 / sqrt(2 * π) * e^(-(x^2 / 2))"


def _ids(region):
    return [(e.text, dict(e.attrib)) for e in region.iter(f"{{{MATH_NS}}}id")]


def _saved(ws, tmp_path, name="out.mcdx"):
    out = tmp_path / name
    ws.save(str(out))
    return read_zip(str(out))


def _layout(worksheet_xml):
    root = etree.fromstring(worksheet_xml)
    tag = f"{{{WS_NS}}}region"
    top = [r.get("region-id") for r in root.find(f"{{{WS_NS}}}regions")]
    parents = {
        r.get("region-id"): next((a.get("region-id") for a in r.iterancestors(tag)), None)
        for r in root.iter(tag)
    }
    return top, parents


def test_open_lists_regions():
    ws = Worksheet.open(SAMPLE)
    regions = ws.regions()
    assert len(regions) == 27
    assert all("original_xml" not in r for r in regions)
    assert ws.region("11")["math_string"] == "N := [[33.18], [0]]"
    assert ws.region("15")["parent_region_id"] == "14"
    assert not ws.dirty


def test_open_save_unedited_is_identical(tmp_path):
    out = tmp_path / "out.mcdx"
    Worksheet.open(SAMPLE).save(str(out))
    with zipfile.ZipFile(SAMPLE) as a, zipfile.ZipFile(out) as b:
        assert a.namelist() == b.namelist()
        for name in a.namelist():
            assert a.read(name) == b.read(name), name


def test_set_math_changes_only_that_region(tmp_path):
    ws = Worksheet.open(SAMPLE)
    ws.set_math("11", "N := [[33.19], [0]]")
    assert ws.dirty
    original = regions_by_id(read_zip(SAMPLE)[WORKSHEET])
    saved = _saved(ws, tmp_path)
    assert list(read_zip(SAMPLE)) == list(saved)  # entry order kept
    edited = regions_by_id(saved[WORKSHEET])
    for rid in original:
        if rid != "11":
            assert canonical(original[rid]) == canonical(edited[rid]), rid
    assert ws.region("11")["math_string"] == "N := [[33.19], [0]]"
    assert b"ns0:" not in saved[WORKSHEET] and b"<ws:" not in saved[WORKSHEET]


def test_set_math_twice_keeps_labels(tmp_path):
    ws = Worksheet.open(SAMPLE)
    ws.set_math("1", F_DEF.replace("/ 2))", "/ 3))"))
    ws.set_math("1", F_DEF.replace("/ 2))", "/ 4))"))
    before = regions_by_id(read_zip(SAMPLE)[WORKSHEET])["1"]
    after = regions_by_id(_saved(ws, tmp_path)[WORKSHEET])["1"]
    assert _ids(after) == _ids(before)


def test_set_math_invalid_raises_and_leaves_region():
    ws = Worksheet.open(SAMPLE)
    with pytest.raises(RepackError):
        ws.set_math("11", "N := ((")
    assert ws.region("11")["math_string"] == "N := [[33.18], [0]]"
    assert not ws.dirty


def test_set_math_drops_result_ref(tmp_path):
    ws = Worksheet.open(SAMPLE)
    assert ws.region("11")["result_ref"] is not None
    ws.set_math("11", "N := [[33.19], [0]]")
    assert ws.region("11")["result_ref"] is None


def test_set_math_on_text_region_raises():
    ws = Worksheet.open(SAMPLE)
    with pytest.raises(ValueError):
        ws.set_math("0", "x := 1")


def test_unknown_region_raises_keyerror():
    ws = Worksheet.open(SAMPLE)
    for call in (lambda: ws.region("999"), lambda: ws.set_math("999", "x := 1"),
                 lambda: ws.delete("999"), lambda: ws.add_math("x := 1", after="999")):
        with pytest.raises(KeyError):
            call()


def test_add_math_after_nested_goes_top_level(tmp_path):
    ws = Worksheet.open(SAMPLE)
    max_id = max(int(r["region_id"]) for r in ws.regions())
    rid = ws.add_math("z := 5", after="15")
    assert rid == str(max_id + 1)
    top, parents = _layout(_saved(ws, tmp_path)[WORKSHEET])
    assert parents[rid] is None
    assert top[top.index("14") + 1] == rid
    region = ws.region(rid)
    assert region["math_string"] == "z := 5"
    anchor = ws.region("14")["attributes"]
    assert float(region["attributes"]["top"]) > float(anchor["top"])
    assert region["attributes"]["left"] == anchor["left"]


def test_add_math_at_end_and_ids_not_reused():
    ws = Worksheet.open(SAMPLE)
    first = ws.add_math("a := 1")
    ws.delete(first)
    second = ws.add_math("b := 2")
    assert int(second) == int(first) + 1
    assert ws.regions()[-1]["region_id"] == second


def test_add_math_invalid_inserts_nothing():
    ws = Worksheet.open(SAMPLE)
    with pytest.raises(RepackError):
        ws.add_math("a := ((")
    assert len(ws.regions()) == 27 and not ws.dirty


def test_move_region_order_and_position(tmp_path):
    ws = Worksheet.open(SAMPLE)
    ws.move("0", after="11")
    saved = _saved(ws, tmp_path)
    top, _parents = _layout(saved[WORKSHEET])
    assert top[top.index("11") + 1] == "0"
    assert top[0] != "0"
    ws2 = Worksheet.open(SAMPLE)
    ws2.move("11", before="0")
    top2, _ = _layout(_saved(ws2, tmp_path, "out2.mcdx")[WORKSHEET])
    assert top2[0] == "11"
    ws3 = Worksheet.open(SAMPLE)
    ws3.move("0", top=123.5, left=45)
    region = ws3.region("0")
    assert float(region["attributes"]["top"]) == 123.5
    assert float(region["attributes"]["left"]) == 45


def test_move_region_rejects_invalid_moves():
    ws = Worksheet.open(SAMPLE)
    with pytest.raises(ValueError, match="inline math"):
        ws.move("15", after="0")
    with pytest.raises(ValueError, match="itself"):
        ws.move("0", after="0")
    with pytest.raises(ValueError, match="not both"):
        ws.move("0", after="11", before="14")
    with pytest.raises(ValueError, match="nothing to move"):
        ws.move("0")
    assert not ws.dirty


def test_delete_header_and_footer_region(tmp_path):
    ws = Worksheet.open(SAMPLE)
    header_id = ws.header_regions()[0]["region_id"]
    footer_id = ws.footer_regions()[0]["region_id"]
    ws.delete_header_region(header_id)
    assert ws.header_regions() == []
    ws.delete_footer_region(footer_id)
    assert ws.footer_regions() == []
    saved = _saved(ws, tmp_path)
    assert b"<region" not in saved["mathcad/header.xml"].split(b"<regions", 1)[1]
    assert b"FlowDocument27.XamlPackage" not in saved["mathcad/_rels/header.xml.rels"]
    assert "mathcad/xaml/FlowDocument27.XamlPackage" not in saved
    reopened = Worksheet.open(str(tmp_path / "out.mcdx"))
    assert reopened.header_regions() == []
    with pytest.raises(KeyError):
        reopened.delete_header_region("999")
    assert not reopened.dirty


def test_add_text_changes_only_worksheet_and_adds_package(tmp_path):
    ws = Worksheet.open(SAMPLE)
    rid = ws.add_text("A new text region", after="11")
    region = ws.region(rid)
    assert region["text"] == "A new text region"
    assert region["type"] == "text"
    saved = _saved(ws, tmp_path)
    original = read_zip(SAMPLE)
    assert saved[WORKSHEET] != original[WORKSHEET]
    assert saved["mathcad/header.xml"] == original["mathcad/header.xml"]
    assert saved["mathcad/footer.xml"] == original["mathcad/footer.xml"]
    # a FlowDocument XamlPackage was added and referenced by worksheet rels
    xaml_entries = [n for n in saved if n.startswith("mathcad/xaml/FlowDocument")]
    assert len(xaml_entries) == len([n for n in original if n.startswith("mathcad/xaml/FlowDocument")]) + 1
    rels = parse_xml(saved["mathcad/_rels/worksheet.xml.rels"])
    item_id = next(e.get("item-idref") for e in parse_xml(saved[WORKSHEET]).iter(f"{{{WS_NS}}}text")
                   if e.get("is-text-block") == "true" and e.get("item-idref"))
    assert any(r.get("Id") == item_id for r in rels)
    # layout: directly after region 11
    top, _parents = _layout(saved[WORKSHEET])
    assert top[top.index("11") + 1] == rid
    reopened = Worksheet.open(str(tmp_path / "out.mcdx"))
    assert reopened.region(rid)["text"] == "A new text region"


def test_add_text_at_end(tmp_path):
    ws = Worksheet.open(SAMPLE)
    rid = ws.add_text("Last text")
    assert ws.regions()[-1]["region_id"] == rid
    assert ws.regions()[-1]["text"] == "Last text"


def test_delete_text_region_deletes_nested():
    ws = Worksheet.open(SAMPLE)
    ws.delete("14")
    ids = {r["region_id"] for r in ws.regions()}
    assert not ids & {"14", "15", "16"}
    assert len(ids) == 24


def test_set_text_keeps_nested_regions(tmp_path):
    ws = Worksheet.open(SAMPLE)
    ws.set_text("14", "new text")
    assert ws.region("14")["text"] == "new text"
    top, parents = _layout(_saved(ws, tmp_path)[WORKSHEET])
    assert parents["15"] == "14" and parents["16"] == "14"


def test_save_refuses_overwrite(tmp_path):
    src = tmp_path / "src.mcdx"
    src.write_bytes(open(SAMPLE, "rb").read())
    ws = Worksheet.open(str(src))
    ws.set_math("11", "N := [[33.19], [0]]")
    with pytest.raises(FileExistsError):
        ws.save()
    existing = tmp_path / "existing.mcdx"
    existing.write_bytes(b"keep me")
    with pytest.raises(FileExistsError):
        ws.save(str(existing))
    assert existing.read_bytes() == b"keep me"
    assert ws.save(overwrite=True) == str(src)
    assert Worksheet.open(str(src)).region("11")["math_string"] == "N := [[33.19], [0]]"


def test_open_rejects_non_mcdx(tmp_path):
    text = tmp_path / "x.mcdx"
    text.write_text("not a zip")
    with pytest.raises(ValueError, match="x.mcdx"):
        Worksheet.open(str(text))
    empty = tmp_path / "empty.mcdx"
    with zipfile.ZipFile(empty, "w") as z:
        z.writestr("other.xml", "<a/>")
    with pytest.raises(ValueError, match="worksheet.xml"):
        Worksheet.open(str(empty))


def test_save_uses_normal_file_permissions(tmp_path):
    import os
    out = tmp_path / "new.mcdx"
    Worksheet.open(SAMPLE).save(str(out))
    umask = os.umask(0)
    os.umask(umask)
    assert (out.stat().st_mode & 0o777) == (0o666 & ~umask)


def test_text_is_read_from_xaml_package():
    ws = Worksheet.open(SAMPLE)
    assert ws.region("0")["text"] == "5.57"
    assert ws.region("14")["text"].strip() == "< 0 ->"


def test_delete_inline_math_is_refused():
    """Prime cannot open a worksheet whose text lost an inline math region."""
    ws = Worksheet.open(SAMPLE)
    with pytest.raises(ValueError, match="inline"):
        ws.delete("25")
    assert ws.region("25") and not ws.dirty


def _id_labels(ws, tmp_path, rid):
    out = tmp_path / f"labels-{id(ws)}-{rid}.mcdx"
    ws.save(str(out))
    region = regions_by_id(read_zip(str(out))[WORKSHEET])[rid]
    return [(e.text, e.get("labels")) for e in region.iter(f"{{{MATH_NS}}}id")]


def test_new_definitions_get_prime_default_labels(tmp_path):
    """Prime marks identifiers being defined with labels="*" (checked in Prime 12)."""
    ws = Worksheet.open(SAMPLE)
    f = ws.add_math("g(x) := x + 1")
    w = ws.add_math("W[3] := 5")
    k = ws.add_math("k := g(2)")
    assert _id_labels(ws, tmp_path, f) == [("g", "*"), ("x", "*"), ("x", None)]
    assert _id_labels(ws, tmp_path, w) == [("W", "*")]
    assert _id_labels(ws, tmp_path, k) == [("k", "*"), ("g", None)]


def test_edit_keeps_original_labels_and_labels_new_names(tmp_path):
    ws = Worksheet.open(SAMPLE)
    ws.set_math("11", "M := [[33.18], [0]]")  # renamed: new name gets "*"
    assert _id_labels(ws, tmp_path, "11") == [("M", "*")]
    ws2 = Worksheet.open(SAMPLE)
    ws2.set_math("11", "N := [[1], [0]]")  # same name keeps its original label
    assert _id_labels(ws2, tmp_path, "11") == [("N", "VARIABLE")]


def test_header_and_footer_regions():
    ws = Worksheet.open(SAMPLE)
    header = ws.header_regions()
    footer = ws.footer_regions()
    assert len(header) == 1 and header[0]["text"] == ""
    assert len(footer) == 1 and footer[0]["text"] == ""
    assert all(r["region_id"] for r in header + footer)


def test_set_footer_text_changes_only_footer(tmp_path):
    ws = Worksheet.open(SAMPLE)
    ws.set_footer_text("Confidential - page footer")
    assert ws.dirty
    saved = _saved(ws, tmp_path)
    original = read_zip(SAMPLE)
    assert saved[WORKSHEET] == original[WORKSHEET]
    assert saved["mathcad/header.xml"] == original["mathcad/header.xml"]
    assert saved["mathcad/footer.xml"] != original["mathcad/footer.xml"]
    assert ws.footer_regions()[0]["text"] == "Confidential - page footer"


def test_set_header_text_changes_only_header(tmp_path):
    ws = Worksheet.open(SAMPLE)
    ws.set_header_text("Date: 2026-12-14")
    saved = _saved(ws, tmp_path)
    original = read_zip(SAMPLE)
    assert saved[WORKSHEET] == original[WORKSHEET]
    assert saved["mathcad/footer.xml"] == original["mathcad/footer.xml"]
    assert saved["mathcad/header.xml"] != original["mathcad/header.xml"]
    assert ws.header_regions()[0]["text"] == "Date: 2026-12-14"


def test_header_and_footer_region_selection():
    ws = Worksheet.open(SAMPLE)
    rid = ws.footer_regions()[0]["region_id"]
    assert ws.set_footer_text("right footer", region_id=rid) == rid
    assert ws.footer_regions()[0]["text"] == "right footer"
    with pytest.raises(KeyError):
        ws.set_footer_text("x", region_id="999")
    with pytest.raises(KeyError):
        ws.set_header_text("x", region_id="999")


def _strip_part_text(src, dst, part):
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dst, "w") as zout:
        for info in zin.infolist():
            data = zin.read(info.filename)
            if info.filename == f"mathcad/{part}.xml":
                root = etree.fromstring(data)
                for region in list(root.iter(f"{{{WS_NS}}}region")):
                    if region.find(f"{{{WS_NS}}}text") is not None:
                        region.getparent().remove(region)
                data = etree.tostring(root)
            zout.writestr(info, data)


def test_add_header_text_when_header_has_no_text_region(tmp_path):
    src = tmp_path / "noheader.mcdx"
    _strip_part_text(SAMPLE, src, "header")
    ws = Worksheet.open(str(src))
    assert ws.header_regions() == []
    with pytest.raises(ValueError, match="no text region"):
        ws.set_header_text("x")
    rid = ws.add_header_text("Added header")
    assert ws.header_regions() == [{"region_id": rid, "text": "Added header"}]
    out = tmp_path / "out.mcdx"
    ws.save(str(out))
    assert Worksheet.open(str(out)).header_regions() == [{"region_id": rid, "text": "Added header"}]


def test_add_footer_text_adds_region_beside_existing(tmp_path):
    ws = Worksheet.open(SAMPLE)
    rid = ws.add_footer_text("Second footer")
    regions = ws.footer_regions()
    assert len(regions) == 2
    assert regions[-1] == {"region_id": rid, "text": "Second footer"}
    saved = _saved(ws, tmp_path)
    assert saved[WORKSHEET] == read_zip(SAMPLE)[WORKSHEET]
    assert b"Second footer" in saved["mathcad/footer.xml"]
