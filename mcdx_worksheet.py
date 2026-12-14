"""Worksheet: read and edit a Mathcad Prime .mcdx in memory.

    ws = Worksheet.open("sheet.mcdx")
    ws.regions()                      # list of region dicts (as in worksheet.yaml)
    ws.set_math("11", "N := [[1], [2]]")
    new_id = ws.add_math("z := 5", after="11")
    ws.save("sheet-edited.mcdx")

Guarantees:
- Unedited content is kept verbatim. Saving an unedited worksheet writes the
  original file bytes.
- Edited math keeps the original's identifier labels, even across repeated
  edits.
- Invalid math raises RepackError, and the worksheet is left unchanged.
- ZIP entries keep their order and compression.
"""

import copy
import io
import os
import tempfile
import zipfile
from typing import Any, Dict, List, Optional, Tuple

from lxml import etree

from mcdx_regions import (
    RepackError,
    all_regions,
    math_from_string,
    parent_region,
    plain_attrs,
    region_to_dict,
    worksheet_root,
    _make_xaml_flowdoc,
)
from mcdx_utils import WS_NS, XAML_NS, parse_xml, to_xml_bytes
from mcdx_xaml import text_lookup

WORKSHEET_XML = "mathcad/worksheet.xml"
HEADER_XML = "mathcad/header.xml"
FOOTER_XML = "mathcad/footer.xml"
PAGE_PARTS = {"header": HEADER_XML, "footer": FOOTER_XML}

# Placement of new regions, in Prime's units (1/96 inch).
NEW_REGION_GAP = 10.0
NEW_REGION_WIDTH = "100"
NEW_REGION_HEIGHT = "20"


def _ws(tag: str) -> str:
    return f"{{{WS_NS}}}{tag}"


class Worksheet:
    """An open .mcdx worksheet. Use :meth:`open` to create one."""

    def __init__(self, path: str, data: bytes, entries: List[Tuple[zipfile.ZipInfo, bytes]], root: etree._Element):
        self.path = path
        self._data = data
        self._entries = entries
        self._root = root
        self._originals: Dict[str, Optional[etree._Element]] = {}
        parts = {info.filename: d for info, d in entries}
        self._text_lookup = text_lookup(parts.get)
        self._part_roots: Dict[str, Optional[etree._Element]] = {}
        self._part_modified: Dict[str, bool] = {}
        for part, name in PAGE_PARTS.items():
            part_data = parts.get(name)
            self._part_roots[part] = parse_xml(part_data) if part_data is not None else None
            self._part_modified[part] = False
        self._max_id = max((int(r.get("region-id")) for r in all_regions(root)
                            if (r.get("region-id") or "").isdigit()), default=-1)
        self._modified = False  # tree differs from the file that was opened
        self.dirty = False      # edits not saved yet

    # -- loading ----------------------------------------------------------

    @classmethod
    def open(cls, path: str) -> "Worksheet":
        with open(path, "rb") as f:
            data = f.read()
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                entries = [(info, z.read(info.filename)) for info in z.infolist()]
        except zipfile.BadZipFile:
            raise ValueError(f"{path}: not a Mathcad Prime .mcdx file (not a ZIP archive)") from None
        worksheet = next((d for info, d in entries if info.filename == WORKSHEET_XML), None)
        if worksheet is None:
            raise ValueError(f"{path}: no {WORKSHEET_XML} inside, not a Mathcad Prime worksheet")
        return cls(path, data, entries, parse_xml(worksheet))

    # -- reading ----------------------------------------------------------

    def regions(self) -> List[Dict[str, Any]]:
        """All regions in document order (nested inline math included)."""
        return [self._as_dict(r) for r in all_regions(self._root)]

    def region(self, rid: str) -> Dict[str, Any]:
        return self._as_dict(self._find(rid))

    def _as_dict(self, region: etree._Element) -> Dict[str, Any]:
        d = region_to_dict(region, self._text_lookup)
        d.pop("original_xml", None)
        return d

    def _find(self, rid: str) -> etree._Element:
        rid = str(rid)
        for r in all_regions(self._root):
            if r.get("region-id") == rid:
                return r
        raise KeyError(f"no region with id {rid!r}")

    # -- editing ----------------------------------------------------------

    def set_math(self, rid: str, text: str) -> None:
        """Replace a math region's content with parsed ``text``."""
        region = self._find(rid)
        math = region.find(_ws("math"))
        if math is None:
            raise ValueError(f"region {rid} is not a math region")
        rid = str(rid)
        if rid not in self._originals:
            self._originals[rid] = copy.deepcopy(math[0]) if len(math) else None
        original = self._originals[rid]
        tag = etree.QName(original).localname if original is not None else ""
        new = self._parse(text, tag, original)
        for child in list(math):
            math.remove(child)
        math.append(new)
        math.attrib.pop("resultRef", None)  # stale; Prime recalculates
        self._touch()

    def set_text(self, rid: str, text: str) -> None:
        """Replace a text region's plain text. Nested inline-math regions stay."""
        region = self._find(rid)
        text_el = region.find(_ws("text"))
        if text_el is None:
            raise ValueError(f"region {rid} is not a text region")
        fd = text_el.find(f"{{{XAML_NS}}}FlowDocument")
        new_fd = _make_xaml_flowdoc(text, dict(fd.attrib) if fd is not None else None)
        if fd is not None:
            text_el.replace(fd, new_fd)
        else:
            text_el.insert(0, new_fd)
        self._touch()

    def add_math(self, text: str, after: Optional[str] = None) -> str:
        """Add a math region and return its id.

        It goes below ``after`` (or below the last region). If ``after`` is
        inline math inside a text region, the new region goes after that text
        region, at the top level.
        """
        regions_el = self._root.find(_ws("regions"))
        if regions_el is None:
            regions_el = etree.SubElement(self._root, _ws("regions"))
        if after is not None:
            anchor = self._find(after)
            while parent_region(anchor) is not None:
                anchor = parent_region(anchor)
        else:
            anchor = regions_el[-1] if len(regions_el) else None

        math_inner = self._parse(text, "", None)
        new_id = str(self._max_id + 1)
        region = etree.Element(_ws("region"))
        region.set("region-id", new_id)
        if anchor is not None:
            top = float(anchor.get("top", "0")) + float(anchor.get("actualHeight", "0")) + NEW_REGION_GAP
            left = anchor.get("left", "0")
        else:
            top, left = 0.0, "0"
        region.set("actualWidth", NEW_REGION_WIDTH)
        region.set("actualHeight", NEW_REGION_HEIGHT)
        region.set("top", repr(top))
        region.set("left", left)
        etree.SubElement(region, _ws("math")).append(math_inner)

        if anchor is not None:
            anchor.addnext(region)
        else:
            regions_el.append(region)
        self._max_id += 1
        self._touch()
        return new_id

    def delete(self, rid: str) -> None:
        """Delete a region (and any regions nested inside it).

        Inline math inside a text region can't be deleted on its own: Prime
        refuses to open a worksheet where the text lost one of its inline
        regions. Delete or rewrite the whole text region instead.
        """
        region = self._find(rid)
        parent = parent_region(region)
        if parent is not None:
            raise ValueError(
                f"region {rid} is inline math inside text region {parent.get('region-id')}; "
                "delete the text region instead"
            )
        region.getparent().remove(region)
        self._touch()

    @staticmethod
    def _parse(text: str, tag: str, original: Optional[etree._Element]) -> etree._Element:
        try:
            return math_from_string(text, tag, original)
        except Exception as e:
            raise RepackError(f"cannot parse math string {text!r}: {e}") from e

    def _touch(self) -> None:
        self._modified = True
        self.dirty = True

    # -- header / footer --------------------------------------------------

    def _part_text_regions(self, part: str) -> List[etree._Element]:
        root = self._part_roots.get(part)
        if root is None:
            return []
        return [r for r in root.iter(_ws("region"))
                if r.find(_ws("text")) is not None]

    def _part_regions(self, part: str) -> List[Dict[str, Any]]:
        result = []
        for region in self._part_text_regions(part):
            text_el = region.find(_ws("text"))
            fd = text_el.find(f"{{{XAML_NS}}}FlowDocument")
            result.append({
                "region_id": region.get("region-id"),
                "text": "".join(fd.itertext()) if fd is not None else "",
            })
        return result

    def _set_part_text(self, part: str, text: str, region_id: Optional[str] = None) -> str:
        regions = self._part_text_regions(part)
        if not regions:
            raise ValueError(f"this file has no text region in the {part}")
        if region_id is None:
            region = regions[0]
        else:
            region = next((r for r in regions if r.get("region-id") == str(region_id)), None)
            if region is None:
                raise KeyError(f"no {part} region with id {region_id!r}")
        text_el = region.find(_ws("text"))
        fd = text_el.find(f"{{{XAML_NS}}}FlowDocument")
        new_fd = _make_xaml_flowdoc(text, dict(fd.attrib) if fd is not None else None)
        if fd is not None:
            text_el.replace(fd, new_fd)
        else:
            text_el.insert(0, new_fd)
        self._part_modified[part] = True
        self.dirty = True
        return region.get("region-id")

    def header_regions(self) -> List[Dict[str, Any]]:
        """Text regions in the page header, in document order."""
        return self._part_regions("header")

    def set_header_text(self, text: str, region_id: Optional[str] = None) -> str:
        """Replace a header region's text (default: the first one). Returns its id."""
        return self._set_part_text("header", text, region_id)

    def footer_regions(self) -> List[Dict[str, Any]]:
        """Text regions in the page footer, in document order."""
        return self._part_regions("footer")

    def set_footer_text(self, text: str, region_id: Optional[str] = None) -> str:
        """Replace a footer region's text (default: the first one). Returns its id."""
        return self._set_part_text("footer", text, region_id)

    # -- saving -----------------------------------------------------------

    def to_bytes(self) -> bytes:
        """The .mcdx file as bytes."""
        if not (self._modified or any(self._part_modified.values())):
            return self._data
        worksheet = None
        if self._modified:
            root = worksheet_root(copy.deepcopy(self._root), plain_attrs(self._root))
            worksheet = to_xml_bytes(root, declaration=False, pretty=False)
        rewritten = {}
        for part, name in PAGE_PARTS.items():
            if self._part_modified[part] and self._part_roots.get(part) is not None:
                rewritten[name] = to_xml_bytes(self._part_roots[part], declaration=False, pretty=False)
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            for info, data in self._entries:
                if info.filename == WORKSHEET_XML and worksheet is not None:
                    data = worksheet
                elif info.filename in rewritten:
                    data = rewritten[info.filename]
                z.writestr(info, data)
        return buf.getvalue()

    def save(self, out_path: Optional[str] = None, overwrite: bool = False) -> str:
        """Write the worksheet to ``out_path`` (default: the file it was opened from).

        Writing over an existing file, the source included, needs
        ``overwrite=True``. Returns the path written.
        """
        target = out_path or self.path
        if os.path.exists(target) and not overwrite:
            raise FileExistsError(f"{target} already exists; pass overwrite=True to replace it")
        data = self.to_bytes()
        directory = os.path.dirname(os.path.abspath(target))
        if os.path.exists(target):
            mode = os.stat(target).st_mode & 0o777
        else:
            umask = os.umask(0)
            os.umask(umask)
            mode = 0o666 & ~umask
        fd, tmp = tempfile.mkstemp(dir=directory, suffix=".mcdx.tmp")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            os.chmod(tmp, mode)
            os.replace(tmp, target)
        except BaseException:
            if os.path.exists(tmp):
                os.remove(tmp)
            raise
        self.dirty = False
        return target
