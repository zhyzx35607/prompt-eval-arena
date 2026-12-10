"""兼容旧导入路径，具体实现位于 ``shareable_report``。"""

from prompt_eval_arena.shareable_report.report import render_report, write_report

__all__ = ["render_report", "write_report"]
