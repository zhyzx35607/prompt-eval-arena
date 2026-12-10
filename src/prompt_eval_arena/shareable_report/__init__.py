"""将已保存的评测结果导出为可离线分享的 HTML 报告。"""

from .report import render_report, write_report

__all__ = ["render_report", "write_report"]
