"""Report Agent: turns Query / Attribution results into a structured report."""

from .render import render_html
from .report_agent import ReportDraft, ReportInputError, build_report, check_input, generate_report

__all__ = ["ReportDraft", "ReportInputError", "build_report", "check_input", "generate_report", "render_html"]
