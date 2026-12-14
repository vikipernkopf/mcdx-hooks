"""Tests for the MCP server (mcdx_mcp), driven in-process through mcp.Client."""

import shutil

import pytest

pytest.importorskip("mcp")

from mcp import Client  # noqa: E402

import mcdx_mcp  # noqa: E402
from conftest import SAMPLE  # noqa: E402
from mcdx_worksheet import Worksheet  # noqa: E402

pytestmark = pytest.mark.anyio


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def sheet(tmp_path):
    path = tmp_path / "sheet.mcdx"
    shutil.copyfile(SAMPLE, path)
    mcdx_mcp.SESSIONS.clear()
    return str(path)


async def call(name, **args):
    async with Client(mcdx_mcp.server) as client:
        return await client.call_tool(name, args)


def _error_text(result):
    return " ".join(getattr(c, "text", "") for c in result.content)


async def test_tools_are_listed():
    async with Client(mcdx_mcp.server) as client:
        names = {t.name for t in (await client.list_tools()).tools}
    assert {"open_worksheet", "list_regions", "read_region", "edit_math", "edit_text", "add_math",
            "add_text", "move_region", "delete_region", "check_math", "notation_help",
            "save_worksheet", "close_worksheet", "list_open_worksheets", "reopen_worksheet",
            "read_header", "set_header_text", "add_header_text", "delete_header_region",
            "read_footer", "set_footer_text", "add_footer_text", "delete_footer_region",
            "verify_in_prime", "reload_in_prime", "export_pdf", "export_xps",
            "recalculate_in_prime"} <= names


async def test_open_list_read(sheet):
    opened = await call("open_worksheet", path=sheet)
    assert opened.structured_content["regions"] == 27
    listed = (await call("list_regions", path=sheet)).structured_content["regions"]
    ws = Worksheet.open(sheet)
    assert {"id": "11", "type": "math", "parent_id": None, "content": ws.region("11")["math_string"]} in listed
    assert {"id": "15", "type": "math", "parent_id": "14", "content": ws.region("15")["math_string"]} in listed
    region = (await call("read_region", path=sheet, region_id="0")).structured_content
    assert region["text"] == "5.57"


async def test_edit_and_save_roundtrip(sheet, tmp_path):
    assert not (await call("edit_math", path=sheet, region_id="11", math="N := [[1], [2]]")).is_error
    added = (await call("add_math", path=sheet, math="z := 5", after="11")).structured_content
    out = str(tmp_path / "out.mcdx")
    saved = (await call("save_worksheet", path=sheet, out_path=out)).structured_content
    assert saved["saved_to"] == out
    ws = Worksheet.open(out)
    assert ws.region("11")["math_string"] == "N := [[1], [2]]"
    assert ws.region(added["region_id"])["math_string"] == "z := 5"


async def test_save_without_overwrite_refuses(sheet):
    await call("edit_math", path=sheet, region_id="11", math="N := [[1], [2]]")
    result = await call("save_worksheet", path=sheet)
    assert result.is_error and "overwrite" in _error_text(result)
    assert not (await call("save_worksheet", path=sheet, overwrite=True)).is_error
    assert Worksheet.open(sheet).region("11")["math_string"] == "N := [[1], [2]]"


async def test_bad_math_returns_tool_error(sheet):
    result = await call("edit_math", path=sheet, region_id="11", math="N := ((")
    assert result.is_error and "cannot parse" in _error_text(result)


async def test_unknown_region_tool_error(sheet):
    result = await call("read_region", path=sheet, region_id="999")
    assert result.is_error and "999" in _error_text(result)


async def test_missing_file_tool_error(tmp_path):
    result = await call("open_worksheet", path=str(tmp_path / "nope.mcdx"))
    assert result.is_error


async def test_check_math():
    ok = (await call("check_math", math="f(x) := x^2 + 1")).structured_content
    assert ok == {"ok": True, "error": None, "normalized": "f(x) := x^2 + 1"}
    bad = (await call("check_math", math="f(x) := ((")).structured_content
    assert bad["ok"] is False and bad["error"]


async def test_close_refuses_unsaved_changes(sheet):
    await call("edit_math", path=sheet, region_id="11", math="N := [[1], [2]]")
    result = await call("close_worksheet", path=sheet)
    assert result.is_error and "unsaved" in _error_text(result)
    assert not (await call("close_worksheet", path=sheet, discard=True)).is_error
    # reopened from disk: the discarded edit is gone
    region = (await call("read_region", path=sheet, region_id="11")).structured_content
    assert region["math_string"] == "N := [[33.18], [0]]"


async def test_footer_read_and_edit(sheet, tmp_path):
    header = (await call("read_footer", path=sheet)).structured_content
    assert header["regions"][0]["text"] == ""
    edited = (await call("set_footer_text", path=sheet, text="Footer text")).structured_content
    assert edited["regions"][0]["text"] == "Footer text"
    out = tmp_path / "out.mcdx"
    await call("save_worksheet", path=sheet, out_path=str(out))
    assert Worksheet.open(str(out)).footer_regions()[0]["text"] == "Footer text"


async def test_list_open_and_reopen(sheet, tmp_path):
    await call("open_worksheet", path=sheet)
    listed = (await call("list_open_worksheets")).structured_content["worksheets"]
    assert {"path": sheet, "regions": 27, "dirty": False} in listed
    await call("edit_math", path=sheet, region_id="11", math="N := [[1], [2]]")
    listed = (await call("list_open_worksheets")).structured_content["worksheets"]
    assert {"path": sheet, "regions": 27, "dirty": True} in listed
    refused = await call("reopen_worksheet", path=sheet)
    assert refused.is_error and "unsaved" in _error_text(refused)
    reopened = (await call("reopen_worksheet", path=sheet, discard=True)).structured_content
    assert reopened["regions"] == 27 and reopened["dirty"] is False
    region = (await call("read_region", path=sheet, region_id="11")).structured_content
    assert region["math_string"] == "N := [[33.18], [0]]"
    # an external edit on disk is picked up by reopening
    ws = Worksheet.open(sheet)
    ws.set_text("0", "changed on disk")
    ws.save(sheet, overwrite=True)
    reopened = (await call("reopen_worksheet", path=sheet)).structured_content
    assert reopened["regions"] == 27
    region = (await call("read_region", path=sheet, region_id="0")).structured_content
    assert region["text"] == "changed on disk"


async def test_move_region(sheet):
    moved = (await call("move_region", path=sheet, region_id="0", after="11",
                        top=120, left=30)).structured_content
    assert moved["region"]["id"] == "0"
    listed = (await call("list_regions", path=sheet)).structured_content["regions"]
    ids = [r["id"] for r in listed]
    assert ids[ids.index("11") + 1] == "0"
    region = (await call("read_region", path=sheet, region_id="0")).structured_content
    assert float(region["attributes"]["top"]) == 120
    assert float(region["attributes"]["left"]) == 30


async def test_delete_header_and_footer_region(sheet, tmp_path):
    header = (await call("read_header", path=sheet)).structured_content["regions"]
    footer = (await call("read_footer", path=sheet)).structured_content["regions"]
    assert header and footer
    assert not (await call("delete_header_region", path=sheet,
                           region_id=header[0]["region_id"])).is_error
    assert not (await call("delete_footer_region", path=sheet,
                           region_id=footer[0]["region_id"])).is_error
    assert (await call("read_header", path=sheet)).structured_content["regions"] == []
    assert (await call("read_footer", path=sheet)).structured_content["regions"] == []
    out = tmp_path / "out.mcdx"
    await call("save_worksheet", path=sheet, out_path=str(out))
    ws = Worksheet.open(str(out))
    assert ws.header_regions() == [] and ws.footer_regions() == []


async def test_add_text(sheet, tmp_path):
    added = (await call("add_text", path=sheet, text="Hello text", after="11")).structured_content
    assert added["region_id"]
    assert added["region"]["type"] == "text"
    assert added["region"]["content"] == "Hello text"
    listed = (await call("list_regions", path=sheet)).structured_content["regions"]
    ids = [r["id"] for r in listed]
    assert ids[ids.index("11") + 1] == added["region_id"]
    out = tmp_path / "out.mcdx"
    await call("save_worksheet", path=sheet, out_path=str(out))
    assert Worksheet.open(str(out)).region(added["region_id"])["text"] == "Hello text"


async def test_add_header_and_footer_text(sheet, tmp_path):
    added = (await call("add_header_text", path=sheet, text="New header")).structured_content
    assert added["region_id"]
    assert added["regions"][-1]["text"] == "New header"
    added_f = (await call("add_footer_text", path=sheet, text="New footer")).structured_content
    assert added_f["regions"][-1]["text"] == "New footer"
    out = tmp_path / "out.mcdx"
    await call("save_worksheet", path=sheet, out_path=str(out))
    ws = Worksheet.open(str(out))
    assert [r["text"] for r in ws.header_regions()] == ["", "New header"]
    assert [r["text"] for r in ws.footer_regions()] == ["", "New footer"]


async def test_stdio_server_answers(sheet):
    """The installed mcdx-mcp command speaks MCP over stdio."""
    import os
    import sys

    from mcp import StdioServerParameters

    exe = os.path.join(os.path.dirname(sys.executable), "mcdx-mcp")
    if not os.path.exists(exe):
        pytest.skip("mcdx-mcp not installed (pip install -e .[mcp])")
    async with Client(StdioServerParameters(command=exe)) as client:
        result = await client.call_tool("list_regions", {"path": sheet})
    assert len(result.structured_content["regions"]) == 27


@pytest.mark.prime
async def test_verify_in_prime(sheet):
    import os

    import prime_check
    if os.environ.get("MCDX_PRIME") != "1" or not prime_check.prime_available():
        pytest.skip("set MCDX_PRIME=1 and install Mathcad Prime under Wine")
    await call("edit_math", path=sheet, region_id="11", math="N := [[1], [2]]")
    await call("add_math", path=sheet, math="z := N[1] + 1", after="11")
    result = (await call("verify_in_prime", path=sheet)).structured_content
    assert result["loaded"] is True, result
    assert result["changed_by_prime"] == []  # Prime keeps our encoding, labels included
    assert result["regions_checked"] == 16  # 15 math regions + the new one
