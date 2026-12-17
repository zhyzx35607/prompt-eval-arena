"""使用真实 CLI 评测和首页入口验证历史基线对比。"""

from smoke_eval_run_diff import main as run_diff_smoke


if __name__ == "__main__":
    run_diff_smoke(homepage_entry=True)
