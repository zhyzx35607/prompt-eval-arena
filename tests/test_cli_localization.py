from prompt_arena.cli import build_parser as build_arena_parser
from prompt_eval_arena.budget_picker.cli import build_parser as build_budget_parser
from prompt_eval_arena.conversation_eval.cli import build_parser as build_conversation_parser


def test_public_cli_help_uses_simplified_chinese_headings():
    positional_help_texts = [
        build_arena_parser().format_help(),
        build_conversation_parser().format_help(),
    ]
    help_texts = [*positional_help_texts, build_budget_parser().format_help()]

    for help_text in positional_help_texts:
        assert "位置参数：" in help_text

    for help_text in help_texts:
        assert "用法：" in help_text
        assert "选项：" in help_text
        assert "usage:" not in help_text
        assert "positional arguments:" not in help_text
        assert "options:" not in help_text
