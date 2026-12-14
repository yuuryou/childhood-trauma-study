# -*- coding: utf-8 -*-
"""
pipeline.py — 每月自動化 pipeline 主調度（childhood_trauma 專案）

依序執行 stages\\s1_search → s2_download → s3_extract → s4_content →
s5_ux → s6_consistency → s7_deploy。任一階段失敗不中斷後續，並將
錯誤記錄到 automation\\staging\\pipeline.log。

全部結束後彙整 automation\\staging\\ 下關鍵結果，寫入
output\\monthly_report_{YYYYMM}.md。

運行方式（由 Marvis 定時任務每月喚醒）：
    python automation\\pipeline.py
"""
from __future__ import annotations

import json
import logging
import sys
import traceback
from datetime import datetime
from pathlib import Path

import yaml

# 確保 automation 目錄在 import 路徑中（支援直接以 python automation/pipeline.py 執行）
def _resolve_project_root(start_file) -> Path:
    """往上尋找同時含 website/、library/、research/ 的專案根。

    相容兩種佈局：automation/ 直接位於專案根下，或已搬入 repo_temp/ 內。
    """
    start = Path(start_file).resolve()
    for parent in start.parents:
        if all((parent / d).is_dir() for d in ("website", "library", "research")):
            return parent
    return start.parents[2]  # 回退：舊佈局 automation/stages/x.py


PROJECT_ROOT = _resolve_project_root(__file__)      # 專案根（childhood_trauma）
AUTOMATION_DIR = Path(__file__).resolve().parent    # automation 目錄本體
sys.path.insert(0, str(AUTOMATION_DIR))

from stages import s1_search, s2_download, s3_extract, s4_content, s5_ux, s6_consistency, s7_deploy  # noqa: E402

STAGING_DIR = AUTOMATION_DIR / "staging"
PROJECT_ROOT_DIR = PROJECT_ROOT
OUTPUT_DIR = PROJECT_ROOT_DIR / "output"
CONFIG_PATH = AUTOMATION_DIR / "config.yaml"

logger = logging.getLogger("pipeline")


def setup_logging() -> None:
    """配置根日誌：輸出到 automation\\staging\\pipeline.log + 控制台。"""
    STAGING_DIR.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    if not root.handlers:
        handler = logging.FileHandler(STAGING_DIR / "pipeline.log", encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
        root.addHandler(handler)
        console = logging.StreamHandler(sys.stdout)
        console.setFormatter(logging.Formatter("[%(levelname)s] %(name)s: %(message)s"))
        root.addHandler(console)
    root.setLevel(logging.INFO)


def load_config() -> dict:
    """載入 automation\\config.yaml。"""
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def run_stage(name: str, func) -> dict | None:
    """
    執行單一階段；失敗記錄 traceback 並返回 None，不中斷後續。
    回傳該階段的 run() 結果 dict。
    """
    logger.info("========== 開始階段 %s ==========", name)
    try:
        result = func()
        logger.info("========== 階段 %s 完成：%s ==========", name, result)
        return result
    except Exception:
        logger.error("階段 %s 執行失敗：\n%s", name, traceback.format_exc())
        return None


def collect_staging_snapshot(results: dict) -> str:
    """
    彙整各階段結果與 staging 關鍵檔案資訊，生成月度報告 Markdown。
    """
    now = datetime.now()
    lines = [
        "# 每月自動化報告",
        "",
        f"- 生成時間：{now.strftime('%Y-%m-%d %H:%M:%S')}",
        "",
        "## 各階段結果",
        "",
        "| 階段 | 狀態 | 摘要 |",
        "| --- | --- | --- |",
    ]
    for name in ("s1_search", "s2_download", "s3_extract", "s4_content", "s5_ux", "s6_consistency", "s7_deploy"):
        res = results.get(name)
        if res is None:
            lines.append(f"| {name} | ❌ 失敗 | 見 pipeline.log |")
        else:
            lines.append(f"| {name} | ✅ 完成 | {json.dumps(res, ensure_ascii=False)} |")
    lines.append("")

    # staging 關鍵檔案快照
    lines.append("## staging 關鍵檔案")
    lines.append("")
    if STAGING_DIR.exists():
        for f in sorted(STAGING_DIR.iterdir()):
            if f.is_file() and f.name not in ("pipeline.log",):
                size = f.stat().st_size
                lines.append(f"- `{f.name}`（{size} bytes）")
    lines.append("")
    return "\n".join(lines)


def write_monthly_report(results: dict) -> str:
    """將彙總報告寫入 output\\monthly_report_{YYYYMM}.md。"""
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    content = collect_staging_snapshot(results)
    path = OUTPUT_DIR / f"monthly_report_{datetime.now().strftime('%Y%m')}.md"
    path.write_text(content, encoding="utf-8")
    logger.info("月度報告已寫入 %s", path)
    return str(path)


def main() -> int:
    """主調度：依序執行 s1~s7 並輸出月度報告。"""
    setup_logging()
    cfg = load_config()
    logger.info("=============================================")
    logger.info("每月自動化 pipeline 開始（config 已載入）")
    logger.info("=============================================")

    stages = [
        ("s1_search", s1_search.run),
        ("s2_download", s2_download.run),
        ("s3_extract", s3_extract.run),
        ("s4_content", s4_content.run),
        ("s5_ux", s5_ux.run),
        ("s6_consistency", s6_consistency.run),
        ("s7_deploy", s7_deploy.run),
    ]

    results: dict[str, dict | None] = {}
    for name, func in stages:
        results[name] = run_stage(name, func)

    report_path = write_monthly_report(results)

    logger.info("=============================================")
    logger.info("pipeline 結束，月度報告：%s", report_path)
    logger.info("=============================================")
    print(f"月度報告: {report_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
