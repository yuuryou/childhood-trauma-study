# -*- coding: utf-8 -*-
"""
s3_extract.py — 每月自動化 pipeline 階段三：新論文資訊彙整

將 s1 產生的 monthly_new_papers.json 中本次新論文的 metadata + 摘要，
彙整成 automation\\staging\\new_papers_summary.md，供後續 Agent 做 LLM
內容萃取使用。本腳本自身不調用任何 LLM。

可獨立執行：python stages\\s3_extract.py
"""
from __future__ import annotations

import json
import logging
import sys
from datetime import date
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
RESEARCH_DIR = PROJECT_ROOT / "research"
NEW_PAPERS_PATH = RESEARCH_DIR / "monthly_new_papers.json"
SUMMARY_PATH = STAGING_DIR / "new_papers_summary.md"

logger = logging.getLogger("s3_extract")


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


def load_papers() -> list[dict]:
    """讀取 s1 產生的新論文清單。"""
    if not NEW_PAPERS_PATH.exists():
        logger.warning("未找到 %s，跳過彙整", NEW_PAPERS_PATH)
        return []
    with open(NEW_PAPERS_PATH, "r", encoding="utf-8") as f:
        data = json.load(f)
    return data if isinstance(data, list) else []


def format_authors(authors) -> str:
    """作者列表格式化：最多列前 6 位，超出以 et al. 表示。"""
    if not authors:
        return "N/A"
    names = [str(a) for a in authors if str(a).strip()]
    if len(names) <= 6:
        return ", ".join(names)
    return ", ".join(names[:6]) + " et al."


def render_summary(papers: list[dict]) -> str:
    """生成 new_papers_summary.md 內容。"""
    lines = [
        "# 每月新論文彙整（供 LLM 內容萃取）",
        "",
        f"- 生成日期：{date.today().isoformat()}",
        f"- 論文總數：{len(papers)}",
        f"- 資料來源：PubMed E-utilities + OpenAlex（近 {len(papers)} 篇待萃取）",
        "",
        "---",
        "",
    ]
    for idx, p in enumerate(papers, start=1):
        title = p.get("title") or "(無標題)"
        authors = format_authors(p.get("authors", []))
        journal = p.get("journal") or "N/A"
        pubdate = p.get("pubdate") or "N/A"
        doi = p.get("doi") or ""
        pmid = p.get("pmid") or ""
        pmcid = p.get("pmcid") or ""
        abstract = (p.get("abstract") or "").strip() or "（暫無摘要）"

        lines += [
            f"## {idx}. {title}",
            "",
            f"- **作者**：{authors}",
            f"- **期刊**：{journal}",
            f"- **發表日期**：{pubdate}",
            f"- **DOI**：{doi or 'N/A'}",
            f"- **PMID**：{pmid or 'N/A'}",
            f"- **PMCID**：{pmcid or 'N/A'}",
            "",
            "**摘要**：",
            "",
            abstract,
            "",
            "---",
            "",
        ]
    return "\n".join(lines)


def run() -> dict:
    """階段三入口：生成 new_papers_summary.md。"""
    setup_logging()
    papers = load_papers()
    if not papers:
        return {"stage": "s3", "papers": 0, "output": str(SUMMARY_PATH)}

    STAGING_DIR.mkdir(parents=True, exist_ok=True)
    content = render_summary(papers)
    SUMMARY_PATH.write_text(content, encoding="utf-8")
    logger.info("=== s3_extract 完成：彙整 %s 篇 → %s ===", len(papers), SUMMARY_PATH)
    return {"stage": "s3", "papers": len(papers), "output": str(SUMMARY_PATH)}


if __name__ == "__main__":
    result = run()
    print(json.dumps(result, ensure_ascii=False, indent=2))
