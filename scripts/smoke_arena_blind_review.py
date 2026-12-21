"""使用真实浏览器验证已保存评测的匿名逐题盲评流程。"""

from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_EVALUATION = ROOT / "examples" / "blind_judging" / "3f91b27a-6d2f-47ce-82f8-1b8dbcc3a641.json"

from smoke_blind_review import main


if not any(
    argument == option or argument.startswith(f"{option}=")
    for argument in sys.argv[1:]
    for option in ("--pairs", "--evaluation")
):
    sys.argv[1:1] = ["--evaluation", str(DEFAULT_EVALUATION)]


if __name__ == "__main__":
    main()
