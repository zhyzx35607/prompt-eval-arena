"""运行完整的真实评测对比 smoke，并从首页进入对比页。"""

from smoke_eval_run_diff import main as run_diff_smoke


def main() -> None:
    run_diff_smoke(homepage_entry=True)


if __name__ == "__main__":
    main()
