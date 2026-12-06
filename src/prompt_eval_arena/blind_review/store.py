"""旧模块路径兼容层。"""

from prompt_eval_arena.blind_voting.store import BlindVotingStore as BlindReviewStore
from prompt_eval_arena.blind_voting.store import render_report

__all__ = ["BlindReviewStore", "render_report"]
