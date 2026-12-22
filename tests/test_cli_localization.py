from pathlib import Path
import os
import subprocess
import sys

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

    budget_help = build_budget_parser().format_help()
    assert "完整的真实令牌用量" in budget_help
    assert "已确认的输入价格" in budget_help
    assert "已确认的输出价格" in budget_help
    assert "任一项缺失时显示为未知" in budget_help
    assert "费用未知的配置不符合预算" in budget_help


def test_blind_review_smoke_help_is_simplified_chinese():
    script = Path(__file__).resolve().parents[1] / "scripts" / "smoke_blind_review.py"
    result = subprocess.run(
        [sys.executable, str(script), "--help"],
        capture_output=True,
        text=True,
        check=True,
    )

    assert "用法：" in result.stdout
    assert "选项：" in result.stdout
    assert "显示此帮助信息并退出" in result.stdout
    assert "--evaluation" in result.stdout
    assert "已保存的双模型评测" in result.stdout
    assert "usage:" not in result.stdout
    assert "options:" not in result.stdout


def test_arena_blind_review_smoke_help_is_simplified_chinese():
    script = Path(__file__).resolve().parents[1] / "scripts" / "smoke_arena_blind_review.py"
    result = subprocess.run(
        [sys.executable, str(script), "--help"],
        capture_output=True,
        text=True,
        check=True,
    )

    assert "用法：" in result.stdout
    assert "选项：" in result.stdout
    assert "显示此帮助信息并退出" in result.stdout
    assert "--evaluation" in result.stdout
    assert "已保存的双模型评测" in result.stdout
    assert "usage:" not in result.stdout
    assert "options:" not in result.stdout


def test_blind_review_smoke_invalid_argument_is_simplified_chinese():
    script = Path(__file__).resolve().parents[1] / "scripts" / "smoke_blind_review.py"
    result = subprocess.run(
        [sys.executable, str(script), "--timeout", "非数字"],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 2
    assert "用法：" in result.stderr
    assert "错误：" in result.stderr
    assert "整数值无效" in result.stderr
    assert "usage:" not in result.stderr


def test_model_value_map_smoke_help_and_argument_errors_are_simplified_chinese():
    script = Path(__file__).resolve().parents[1] / "scripts" / "smoke_model_value_map.py"
    help_result = subprocess.run(
        [sys.executable, str(script), "--help"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "用法：" in help_result.stdout
    assert "选项：" in help_result.stdout
    assert "显示此帮助信息并退出" in help_result.stdout
    assert "真实模型服务" in help_result.stdout
    assert "usage:" not in help_result.stdout

    error_result = subprocess.run(
        [sys.executable, str(script), "--timeout", "非数字"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert error_result.returncode == 2
    assert "用法：" in error_result.stderr
    assert "整数值无效" in error_result.stderr
    assert "usage:" not in error_result.stderr


def test_model_value_map_cli_help_is_simplified_chinese():
    project_root = Path(__file__).resolve().parents[1]
    environment = os.environ.copy()
    environment["PYTHONPATH"] = str(project_root / "src")
    result = subprocess.run(
        [sys.executable, "-m", "prompt_eval_arena", "value-map", "--help"],
        cwd=project_root,
        env=environment,
        capture_output=True,
        text=True,
        check=True,
    )

    assert "用法：" in result.stdout
    assert "选项：" in result.stdout
    assert "根据已保存评测中的真实耗时和 token 用量比较模型" in result.stdout
    assert "已保存评测的编号" in result.stdout
    assert "费用显示未知" in result.stdout
    assert "未知费用不符合预算" in result.stdout
    assert "导出筛选后的 CSV 文件" in result.stdout
    assert "usage:" not in result.stdout
