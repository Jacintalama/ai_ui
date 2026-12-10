"""Native Open WebUI tools run inside this service too (agent_tools._run_native),
so what they import must be installed here, not only in Open WebUI.

2026-12-10: the main chat's spreadsheet answered "openpyxl isn't installed".
"""
import pathlib
import re

REQ = (pathlib.Path(__file__).parents[1] / "requirements.txt").read_text(encoding="utf8")


def test_the_excel_tool_can_run_here():
    assert re.search(r"(?im)^openpyxl\b", REQ)
