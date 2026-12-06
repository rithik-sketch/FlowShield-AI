"""Streamlit AppTest smoke tests verifying multipage navigation and zero uncaught exceptions."""

from __future__ import annotations

from pathlib import Path

from streamlit.testing.v1 import AppTest

ROOT_DIR = Path(__file__).resolve().parents[1]


def test_streamlit_all_pages_render_without_exceptions():
    at = AppTest.from_file(str(ROOT_DIR / "app.py"), default_timeout=20).run()
    assert not at.exception

    for page_path in (
        "dashboard/pages/workflow_monitor.py",
        "dashboard/pages/ai_investigation.py",
        "dashboard/pages/recovery_center.py",
        "dashboard/pages/failure_intelligence.py",
        "dashboard/pages/audit_history.py",
        "dashboard/pages/evaluation_center.py",
        "dashboard/pages/integrations_admin.py",
    ):
        at.switch_page(page_path).run()
        assert not at.exception, f"Exception on page {page_path}: {at.exception}"
