# -*- coding: utf-8 -*-
"""
s4_content.py — 每月自動化 pipeline 階段四：內容合入網站與索引同步

讀取 automation\\staging\\content_plan.json（由 Agent 基於 new_papers_summary.md
的 LLM 萃取結果產生），將新內容合入 website\\ 對應三語 HTML，並同步更新
library\\INDEX.md、references_database.md、papers_index.json 三份索引。

content_plan.json 結構（示意）：
[
  {
    "lang": "zh-Hant",                      # zh-Hant / zh-Hans / en
    "section_id": "trauma-in-body",         # 目標 section 的 id
    "title": "新的小節標題",
    "html_fragment": "<h3>...</h3><p>...</p>",  # 插入到目標 section 結尾前
    "papers": [                             # 可選：本條目關聯的新論文
      {"title": "...", "authors": "...", "year": "2026",
       "journal": "...", "doi": "...", "direction": "08_emotion_regulation"}
    ]
  }
]

若 content_plan.json 不存在則跳過並記日誌。

可獨立執行：python stages\\s4_content.py
"""
from __future__ import annotations

import html as html_lib
import json
import logging
import re
import sys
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
LIBRARY_DIR = PROJECT_ROOT / "library"
RESEARCH_DIR = PROJECT_ROOT / "research"
CONTENT_PLAN_PATH = STAGING_DIR / "content_plan.json"
INDEX_MD_PATH = LIBRARY_DIR / "INDEX.md"
REFERENCES_DB_PATH = RESEARCH_DIR / "references_database.md"
PAPERS_INDEX_PATH = RESEARCH_DIR / "papers_index.json"

# 三語主指南頁 → 目標檔案映射
LANG_HTML = {
    "zh-Hant": WEBSITE_DIR / "CPTSD childhood trauma.html",
    "zh-Hans": WEBSITE_DIR / "CPTSD childhood trauma-cn.html",
    "en": WEBSITE_DIR / "cptsd-en.html",
}

logger = logging.getLogger("s4_content")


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


def load_content_plan() -> list[dict]:
    """讀取 content_plan.json；不存在時返回空列表（調用方負責記日誌）。"""
    if not CONTENT_PLAN_PATH.exists():
        return []
    with open(CONTENT_PLAN_PATH, "r", encoding="utf-8") as f:
        data = json.load(f)
    return data if isinstance(data, list) else []


def find_section_bounds(html: str, section_id: str) -> tuple[int, int, int] | None:
    """
    定位 <section id="{section_id}"> 的邊界。
    返回 (區塊起點 index, 內容區結束 index 即 </section> 起點, </section> 結束後 index)；
    找不到返回 None。
    """
    start_pat = re.compile(r'<section\b[^>]*\bid\s*=\s*["\']' + re.escape(section_id) + r'["\']', re.IGNORECASE)
    m = start_pat.search(html)
    if not m:
        return None
    # 從開頭標籤後尋找第一個獨立的 </section>（不處理深層嵌套，網站 section 為平級）
    close_pat = re.compile(r"</section\s*>", re.IGNORECASE)
    cm = close_pat.search(html, m.end())
    if not cm:
        return None
    return m.start(), cm.start(), cm.end()


def find_section_end(html: str, section_id: str) -> tuple[int, int] | None:
    """
    定位 <section id="{section_id}"> 的起始位置與對應 </section> 結束位置。
    返回 (開頭標籤起始 index, 對應 </section> 結束後 index)；找不到返回 None。
    """
    bounds = find_section_bounds(html, section_id)
    if not bounds:
        return None
    return bounds[0], bounds[2]


_TAG_ONLY_RE = re.compile(r"<[^>]+>")
_H3_CAPTURE_RE = re.compile(r"<h3\b[^>]*>(.*?)</h3\s*>", re.IGNORECASE | re.DOTALL)
_WS_RE = re.compile(r"\s+")


def normalize_text(text: str) -> str:
    """去標籤、解 HTML 實體、壓縮空白，得到用於重複比對的純文字。"""
    plain = _TAG_ONLY_RE.sub(" ", text or "")
    plain = html_lib.unescape(plain)
    return _WS_RE.sub(" ", plain).strip()


def extract_h3_title(fragment: str) -> str:
    """取出 fragment 內第一個 <h3> 的正規化標題文字（無 h3 則返回空字串）。"""
    m = _H3_CAPTURE_RE.search(fragment or "")
    return normalize_text(m.group(1)) if m else ""


def detect_duplicate(region_html: str, fragment: str) -> str | None:
    """
    冪等判斷：fragment 是否已存在於目標 section 內容區內。
    命中時返回原因（same_h3 / same_fragment），未命中返回 None。
    """
    title = extract_h3_title(fragment)
    if title:
        existing_titles = {normalize_text(t) for t in _H3_CAPTURE_RE.findall(region_html)}
        existing_titles.discard("")
        if title in existing_titles:
            return "same_h3"
    body = normalize_text(fragment)
    if body and body in normalize_text(region_html):
        return "same_fragment"
    return None


def insert_fragment(html: str, section_id: str, fragment: str) -> tuple[str, str]:
    """
    將 html_fragment 插入到目標 section 的 </section> 之前（冪等，可重複執行）。

    返回 (處理後 html, 狀態)：
      - "inserted"        ：本次已插入
      - "duplicate"       ：目標 section 內已存在相同 <h3> 標題或相同 fragment，跳過注入
      - "empty_fragment"  ：fragment 為空，跳過注入
      - "section_not_found"：找不到目標 section，未修改
    """
    bounds = find_section_bounds(html, section_id)
    if not bounds:
        return html, "section_not_found"
    block_start, inner_end, _ = bounds
    if not (fragment or "").strip():
        logger.warning("section %s 的 html_fragment 為空，跳過注入", section_id)
        return html, "empty_fragment"
    reason = detect_duplicate(html[block_start:inner_end], fragment)
    if reason:
        logger.info("跳過重複注入：section=%s 已存在相同內容（%s），HTML 未修改", section_id, reason)
        return html, "duplicate"
    # 在 </section> 前插入片段
    new_html = html[:inner_end] + "\n        " + fragment.strip() + "\n    " + html[inner_end:]
    return new_html, "inserted"


# ------------------------------------------------------------
# 三份索引同步
# ------------------------------------------------------------
def update_index_md(plan_papers: list[dict]) -> int:
    """將新論文條目追加到 library\\INDEX.md 表格。"""
    if not INDEX_MD_PATH.exists():
        logger.warning("未找到 %s，跳過 INDEX.md 更新", INDEX_MD_PATH)
        return 0
    text = INDEX_MD_PATH.read_text(encoding="utf-8")
    # 找出最後一個表格行號，作為新 id 起始（INDEX.md 首列為序號）
    rows = [ln for ln in text.splitlines() if ln.strip().startswith("|") and "|" in ln[1:]]
    last_id = 0
    for ln in rows:
        cells = [c.strip() for c in ln.strip().strip("|").split("|")]
        if cells and cells[0].isdigit():
            last_id = max(last_id, int(cells[0]))

    added = 0
    for p in plan_papers:
        title = p.get("title", "")
        if not title or title in text:
            continue
        last_id += 1
        authors = p.get("authors", "")
        year = p.get("year", "")
        journal = p.get("journal", "")
        direction = p.get("direction", "08_emotion_regulation")
        # 依 INDEX.md 現有欄位順序：| # | Year | Title | Authors | Journal | PDF | Sources |
        new_row = f"| {last_id} | {year} | {title} | {authors} | {journal} | - | {direction} |"
        text = text.rstrip() + "\n" + new_row + "\n"
        added += 1

    if added:
        INDEX_MD_PATH.write_text(text, encoding="utf-8")
        logger.info("INDEX.md 新增 %s 條", added)
    return added


def update_references_database(plan_papers: list[dict]) -> int:
    """將新論文追加到 research\\references_database.md（保留 AIGC 頭）。"""
    if not REFERENCES_DB_PATH.exists():
        logger.warning("未找到 %s，跳過更新", REFERENCES_DB_PATH)
        return 0
    text = REFERENCES_DB_PATH.read_text(encoding="utf-8")
    # 保留開頭的 YAML frontmatter（若存在）
    frontmatter = ""
    body = text
    if text.startswith("---"):
        parts = text.split("---", 2)
        if len(parts) >= 3:
            frontmatter = "---" + parts[1] + "---"
            body = parts[2]

    added = 0
    lines = []
    for p in plan_papers:
        title = p.get("title", "")
        if not title or title in text:
            continue
        authors = p.get("authors", "")
        year = p.get("year", "")
        journal = p.get("journal", "")
        doi = p.get("doi", "")
        direction = p.get("direction", "08_emotion_regulation")
        citation = f"{authors} ({year}). {title}. {journal}."
        lines.append(f"### {title}")
        lines.append("")
        lines.append(f"- **Citation**: {citation}")
        lines.append(f"- **Direction**: {direction}")
        if doi:
            lines.append(f"- **DOI**: https://doi.org/{doi}")
        lines.append("")
        added += 1

    if added:
        new_body = body.rstrip() + "\n\n" + "\n".join(lines) + "\n"
        REFERENCES_DB_PATH.write_text(frontmatter + "\n" + new_body, encoding="utf-8")
        logger.info("references_database.md 新增 %s 條", added)
    return added


def update_papers_index(plan_papers: list[dict]) -> int:
    """將新論文追加到 research\\papers_index.json（保留既有條目）。"""
    data: list[dict] = []
    if PAPERS_INDEX_PATH.exists():
        try:
            with open(PAPERS_INDEX_PATH, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception as exc:
            logger.warning("papers_index.json 解析失敗（%s），將重建", exc)
            data = []
    if not isinstance(data, list):
        data = []

    existing_titles = {str(p.get("title", "")).strip().lower() for p in data}
    max_id = max((int(p.get("id", 0)) for p in data if str(p.get("id", "")).isdigit()), default=0)

    added = 0
    for p in plan_papers:
        title = str(p.get("title", "")).strip()
        if not title or title.lower() in existing_titles:
            continue
        max_id += 1
        data.append({
            "id": max_id,
            "direction": p.get("direction", "08_emotion_regulation"),
            "authors": p.get("authors", ""),
            "year": p.get("year", ""),
            "title": title,
            "journal": p.get("journal", ""),
            "doi": p.get("doi", ""),
            "full_citation": f"{p.get('authors', '')} ({p.get('year', '')}). {title}. {p.get('journal', '')}.",
        })
        added += 1

    if added:
        with open(PAPERS_INDEX_PATH, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        logger.info("papers_index.json 新增 %s 條", added)
    return added


def run() -> dict:
    """階段四入口：依 content_plan 合入 HTML 與三份索引。"""
    setup_logging()
    plan = load_content_plan()
    if not plan:
        logger.info("content_plan.json 不存在或為空，跳過 s4_content")
        return {"stage": "s4", "skipped": True, "html_updated": 0, "papers_added": 0}

    html_updated = 0
    html_skipped_duplicate = 0
    for item in plan:
        lang = item.get("lang", "")
        section_id = item.get("section_id", "")
        fragment = item.get("html_fragment", "")
        target = LANG_HTML.get(lang)
        if not target or not target.exists():
            logger.warning("語言 %s 的目標檔案不存在，跳過: %s", lang, target)
            continue
        html = target.read_text(encoding="utf-8")
        new_html, status = insert_fragment(html, section_id, fragment)
        if status == "section_not_found":
            logger.warning("在 %s 中找不到 section id=%s，跳過插入", target.name, section_id)
            continue
        if status == "duplicate":
            html_skipped_duplicate += 1
            logger.info("已存在相同內容，跳過注入：%s → section %s（%s）", target.name, section_id, lang)
            continue
        if status != "inserted":
            continue
        target.write_text(new_html, encoding="utf-8")
        html_updated += 1
        logger.info("已合入 %s → section %s（%s）", target.name, section_id, lang)

    # 收集所有條目中的 papers 並同步三份索引
    plan_papers = []
    for item in plan:
        plan_papers.extend(item.get("papers", []) or [])
    idx_added = update_index_md(plan_papers)
    db_added = update_references_database(plan_papers)
    pi_added = update_papers_index(plan_papers)

    logger.info("=== s4_content 完成：HTML 更新 %s 頁，重複跳過 %s 條，索引新增 %s/%s/%s 條 ===",
                html_updated, html_skipped_duplicate, idx_added, db_added, pi_added)
    return {
        "stage": "s4",
        "html_updated": html_updated,
        "html_skipped_duplicate": html_skipped_duplicate,
        "papers_added": len(plan_papers),
        "index_md": idx_added,
        "references_db": db_added,
        "papers_index": pi_added,
    }


if __name__ == "__main__":
    result = run()
    print(json.dumps(result, ensure_ascii=False, indent=2))
