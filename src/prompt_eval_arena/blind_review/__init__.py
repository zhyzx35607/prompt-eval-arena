"""兼容旧导入路径的匿名答案投票接口。"""

from prompt_eval_arena.blind_voting import BlindVotingStore as BlindReviewStore
from prompt_eval_arena.blind_voting import render_report

__all__ = ["BlindReviewStore", "render_report"]
