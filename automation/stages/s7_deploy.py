# -*- coding: utf-8 -*-
"""
s7_deploy.py — 每月自動化 pipeline 階段七：備份與部署

職責：
  1. 執行前以 robocopy 對 website\\ 做快照備份到 website-backup-{yyyyMMdd-HHmmss}。
  2. 在 repo_temp\\ 內執行 git add -A、commit（訊息含日期與本次論文數）、push
     到 remote（github.com/yuuryou/childhood-trauma-study.git，main 分支）。
  3. push 失敗僅記日誌，不中斷 pipeline。

可獨立執行：python stages\\s7_deploy.py
"""
from __future__ import annotations

import json
import logging
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

def _resolve_project_root(start_file) -> Path:
    """往上尋找同時含 website/、library/、research/ 的專案根。

    相容兩種佈局：automation/ 直接位於專案根下，或已搬入 repo_temp/ 內。
    """
    start = Path(start_file).resolve()
    for parent in start.parents:
        if all((parent / d).is_dir() for d in ("website", "library", "research")):
            return parent
    return start.parents[2]  # 回退：舊佈局 automation/stages/x.py


PROJECT_ROOT = _resolve_project_root(__file__)
AUTOMATION_DIR = Path(__file__).resolve().parents[1]
STAGING_DIR = AUTOMATION_DIR / "staging"
WEBSITE_DIR = PROJECT_ROOT / "website"
REPO_TEMP_DIR = PROJECT_ROOT / "repo_temp"
CONFIG_PATH = AUTOMATION_DIR / "config.yaml"

logger = logging.getLogger("s7_deploy")


def setup_logging() -> None:
    """配置日誌輸出到 automation\\staging\\pipeline.log（重複調用安全）。"""
    STAGING_DIR.mkdir(parents=True, exist_ok=True)
    if not logger.handlers:
        handler = logging.FileHandler(STAGING_DIR / "pipeline.log", encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        logger.propagate = False  # 避免與 pipeline 根 logger 重複輸出
        console = logging.StreamHandler(sys.stdout)
        console.setFormatter(logging.Formatter("[%(levelname)s] %(name)s: %(message)s"))
        logger.addHandler(console)


def run_git(args: list[str], cwd: Path) -> tuple[bool, str]:
    """執行 git 命令，回傳 (成功與否, 輸出)。"""
    try:
        proc = subprocess.run(
            ["git", "-C", str(cwd)] + args,
            capture_output=True,
            text=True,
            timeout=300,
            encoding="utf-8",
            errors="replace",
        )
        out = (proc.stdout or "") + (proc.stderr or "")
        return proc.returncode == 0, out.strip()
    except Exception as exc:
        return False, str(exc)


def copy_tree(src: Path, dst: Path) -> tuple[bool, str]:
    """
    跨平台遞迴複製（取代 Windows 專屬 robocopy）。
    macOS / Linux 用 shutil.copytree(dirs_exist_ok=True)；Windows 仍優先 robocopy，
    不存在時自動回退 shutil。
    """
    try:
        if sys.platform.startswith("win"):
            try:
                proc = subprocess.run(
                    ["robocopy", str(src), str(dst), "/E", "/NFL", "/NDL", "/NJH", "/NJS"],
                    capture_output=True, text=True, timeout=600,
                    encoding="utf-8", errors="replace",
                )
                if proc.returncode < 8:
                    return True, ""
            except Exception:
                pass  # 回退 shutil
        shutil.copytree(src, dst, dirs_exist_ok=True)
        return True, ""
    except Exception as exc:
        return False, str(exc)


def backup_website() -> str:
    """對 website\\ 做快照備份，回傳備份目錄路徑（跨平台）。"""
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_dir = PROJECT_ROOT / f"website-backup-{stamp}"
    if not WEBSITE_DIR.exists():
        logger.warning("website\\ 不存在，跳過備份")
        return ""
    ok, err = copy_tree(WEBSITE_DIR, backup_dir)
    if not ok:
        logger.error("website 備份異常: %s", err)
        return ""
    logger.info("website 快照完成 → %s", backup_dir)
    return str(backup_dir)


def sync_website_to_repo() -> bool:
    """將 website\\ 完整同步到 repo_temp\\（保留 .git），確保 git 部署內容與網站一致。"""
    if not WEBSITE_DIR.exists() or not REPO_TEMP_DIR.exists():
        logger.warning("website 或 repo_temp 不存在，跳過同步")
        return False
    ok, err = copy_tree(WEBSITE_DIR, REPO_TEMP_DIR)
    if not ok:
        logger.error("website 同步異常: %s", err)
        return False
    logger.info("website 已同步至 repo_temp")
    return True


def deploy_git(papers_count: int) -> tuple[bool, str]:
    """在 repo_temp\\ 內 add/commit/push。回傳 (是否成功, 說明)。"""
    if not REPO_TEMP_DIR.exists():
        return False, f"repo_temp 目錄不存在: {REPO_TEMP_DIR}"
    if not (REPO_TEMP_DIR / ".git").exists():
        return False, "repo_temp 不是 git 倉庫（缺少 .git），請先手動 clone"

    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    commit_msg = f"Monthly automation update {stamp}: {papers_count} new papers"

    ok_add, out_add = run_git(["add", "-A"], REPO_TEMP_DIR)
    if not ok_add:
        return False, f"git add 失敗: {out_add}"

    # commit：若無變更則 git 會失敗（exit 1），視為「無需提交」，不算錯誤
    ok_commit, out_commit = run_git(["commit", "-m", commit_msg], REPO_TEMP_DIR)
    if not ok_commit:
        if "nothing to commit" in out_commit or "no changes" in out_commit.lower():
            logger.info("無變更可提交，跳過 push")
            return True, "無變更，未提交"
        return False, f"git commit 失敗: {out_commit}"

    ok_push, out_push = run_git(["push", "origin", "HEAD:main"], REPO_TEMP_DIR)

    # remote 有新提交被拒（fetch first / non-fast-forward）→ pull --rebase 後重試一次
    if not ok_push and any(k in out_push for k in ("fetch first", "non-fast-forward", "rejected")):
        logger.warning("push 被拒（remote 有新提交），嘗試 pull --rebase 後重試")
        ok_pull, out_pull = run_git(["pull", "--rebase", "--autostash", "origin", "main"], REPO_TEMP_DIR)
        if ok_pull:
            ok_push, out_push = run_git(["push", "origin", "HEAD:main"], REPO_TEMP_DIR)
        else:
            run_git(["rebase", "--abort"], REPO_TEMP_DIR)
            logger.error("pull --rebase 失敗，已 abort: %s", out_pull)
            return False, f"push 被拒且 rebase 失敗: {out_pull}"

    if not ok_push:
        if any(k in out_push for k in ("could not read Username", "Authentication failed", "Permission denied")):
            out_push += "（非互動環境無 GitHub 憑證：請設定 SSH remote 或提供 GITHUB_TOKEN/PAT，見改進檔）"
        logger.error("git push 失敗（不中斷 pipeline）: %s", out_push)
        return False, f"git push 失敗: {out_push}"

    logger.info("git commit + push 成功：%s", commit_msg)
    return True, commit_msg


def run() -> dict:
    """階段七入口：備份 website 並部署 repo_temp。"""
    setup_logging()
    # 從 staging 統計本次論文數（若 s1 輸出存在則讀取）
    papers_count = 0
    new_papers_path = PROJECT_ROOT / "research" / "monthly_new_papers.json"
    if new_papers_path.exists():
        try:
            papers_count = len(json.loads(new_papers_path.read_text(encoding="utf-8")))
        except Exception:
            papers_count = 0

    backup_dir = backup_website()
    sync_website_to_repo()
    deploy_ok, deploy_msg = deploy_git(papers_count)

    logger.info("=== s7_deploy 完成：backup=%s，deploy=%s ===", backup_dir or "無", deploy_msg)
    return {
        "stage": "s7",
        "backup_dir": backup_dir,
        "deploy_ok": deploy_ok,
        "deploy_msg": deploy_msg,
        "papers_count": papers_count,
    }


if __name__ == "__main__":
    result = run()
    print(json.dumps(result, ensure_ascii=False, indent=2))
