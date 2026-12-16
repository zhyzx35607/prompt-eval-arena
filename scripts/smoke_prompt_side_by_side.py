"""在真实 CLI 与本地网页中验证提示词并排对比。"""

from smoke_eval_run_diff import main as run_diff_smoke


def main() -> None:
    run_diff_smoke(homepage_entry=True)


if __name__ == "__main__":
    main()
