"""Compatibility wrapper forwarding legacy ui_components imports to dashboard.components."""

from __future__ import annotations

from dashboard.components import (
    STATUS_COLORS,
    inject_custom_css,
    render_page_header,
    render_status_badge,
    status_badge,
)

__all__ = [
    "STATUS_COLORS",
    "inject_custom_css",
    "render_page_header",
    "render_status_badge",
    "status_badge",
]
