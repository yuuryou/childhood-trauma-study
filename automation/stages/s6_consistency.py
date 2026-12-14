# -*- coding: utf-8 -*-
"""
s6_consistency.py — 每月自動化 pipeline 階段六：一致性檢查與索引重建

職責：
  1. 以 library\\INDEX.md 為唯一數據源，重建 research\\references_database.md
     與 research\\papers_index.json。
  2. 檢查三語頁面互相導航連結一致性（相對連結指向的檔案是否存在）。
  3. 掃描 research\\s4/s6/s7/s8/s12_semantic.json 是否為空檔（2 bytes 左右），
     是則寫入 automation\\staging\\semantic_gaps.txt 待補清單。

可獨立執行：python stages\\s6_consistency.py
"""
from __future__ import annotations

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
INDEX_MD_PATH = LIBRARY_DIR / "INDEX.md"
REFERENCES_DB_PATH = RESEARCH_DIR / "references_database.md"
PAPERS_INDEX_PATH = RESEARCH_DIR / "papers_index.json"
SEMANTIC_GAPS_PATH = STAGING_DIR / "semantic_gaps.txt"

# 空檔掃描：research\\ 下所有 *semantic.json，小於等於 4 bytes（2 bytes 左右）即視為空檔
EMPTY_SEMANTIC_PATTERN = "*semantic.json"
EMPTY_SEMANTIC_MAX_BYTES = 4

# INDEX.md Sources 欄位 → 方向中文名映射（用於 references_database.md 分組）
DIRECTION_NAMES = {
    "01_cptsd_overview": "CPTSD 概述",
    "02_polyvagal": "多迷走神經理論",
    "03_dissociation": "解離",
    "04_neuroscience": "神經科學",
    "05_attachment": "依附理論",
    "06_emotion_regulation": "情緒調節",
    "07_somatic_experiencing": "身體體驗",
    "08_developmental_trauma": "發展性創傷",
    "09_research_methods": "研究方法",
    "10_clinical_applications": "臨床應用",
    "11_pharmacology": "藥物治療",
    "12_psychotherapy": "心理治療",
    "13_misc": "其他",
}

logger = logging.getLogger("s6_consistency")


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


# ------------------------------------------------------------
# 1) 解析 INDEX.md 並重建兩份索引
# ------------------------------------------------------------
def parse_index_md() -> list[dict]:
    """解析 library\\INDEX.md 表格，回傳條目列表。

    容錯處理：
      - 表頭行僅以首列 "#" 判斷（避免期刊名含 "Journal" 誤判為表頭）；
      - 部分行僅 5 列（缺 PDF/Sources，歷史格式瑕疵），補預設值而非丟棄。
    """
    if not INDEX_MD_PATH.exists():
        logger.warning("未找到 %s，無法重建索引", INDEX_MD_PATH)
        return []
    rows = []
    for ln in INDEX_MD_PATH.read_text(encoding="utf-8").splitlines():
        line = ln.strip()
        if not line.startswith("|"):
            continue
        cells = [c.strip() for c in line.strip("|").split("|")]
        # 跳過表頭行（首列 #）與分隔行
        if cells and cells[0].startswith("#"):
            continue
        if set(line) <= {"|", "-", " ", ":"}:
            continue
        # 數據行首列必須為數字序號
        if not cells or not cells[0].isdigit():
            continue
        # 補齊缺失列（INDEX.md 正常 7 列；歷史瑕疵行可能只有 5 列）
        while len(cells) < 7:
            cells.append("")
        rows.append({
            "id": cells[0],
            "year": cells[1],
            "title": cells[2],
            "authors": cells[3],
            "journal": cells[4],
            "pdf": cells[5] or "-",
            "sources": cells[6] or "13_misc",
        })
    logger.info("INDEX.md 解析出 %s 條", len(rows))
    return rows


def clean_journal(raw: str) -> str:
    """清洗歷史瑕疵期刊名（如 '@{name=Child abuse & neglect; pages=...}' → 'Child abuse & neglect'）。"""
    raw = (raw or "").strip()
    m = re.match(r"^@\{name=([^;}]+)", raw)
    return m.group(1).strip() if m else raw


def rebuild_references_database(entries: list[dict]) -> int:
    """以 INDEX.md 條目重建 references_database.md（保留原 YAML frontmatter）。"""
    if not entries:
        return 0
    # 讀取原檔保留 frontmatter 頭
    frontmatter = ""
    if REFERENCES_DB_PATH.exists():
        text = REFERENCES_DB_PATH.read_text(encoding="utf-8")
        if text.startswith("---"):
            parts = text.split("---", 2)
            if len(parts) >= 3:
                frontmatter = "---" + parts[1] + "---"

    # 依方向分組
    by_dir: dict[str, list[dict]] = {}
    for e in entries:
        for src in [s.strip() for s in e["sources"].split(",") if s.strip()]:
            by_dir.setdefault(src, []).append(e)

    lines = [frontmatter, "", "# 參考文獻資料庫（自動重建自 library\\INDEX.md）", "",
             f"- 文獻總數：{len(entries)} 篇", f"- 方向分組：{len(by_dir)} 個", "", "---", ""]
    for direction in sorted(by_dir):
        name = DIRECTION_NAMES.get(direction, direction)
        lines.append(f"## {name}（{direction}）")
        lines.append("")
        for e in by_dir[direction]:
            journal = clean_journal(e["journal"])
            lines.append(f"### {e['title']}")
            lines.append("")
            lines.append(f"- **Citation**: {e['authors']} ({e['year']}). {e['title']}. {journal}.")
            lines.append(f"- **Direction**: {direction}")
            lines.append("")
        lines.append("---")
        lines.append("")

    REFERENCES_DB_PATH.write_text("\n".join(lines), encoding="utf-8")
    logger.info("references_database.md 重建完成（%s 篇）", len(entries))
    return len(entries)


def rebuild_papers_index(entries: list[dict]) -> int:
    """以 INDEX.md 條目重建 papers_index.json。"""
    data = []
    for idx, e in enumerate(entries, start=1):
        journal = clean_journal(e["journal"])
        data.append({
            "id": idx,
            "direction": e["sources"],
            "authors": e["authors"],
            "year": e["year"],
            "title": e["title"],
            "journal": journal,
            "doi": "",
            "full_citation": f"{e['authors']} ({e['year']}). {e['title']}. {journal}.",
        })
    with open(PAPERS_INDEX_PATH, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    logger.info("papers_index.json 重建完成（%s 條）", len(data))
    return len(data)


# ------------------------------------------------------------
# 2) 三語頁面導航一致性
# ------------------------------------------------------------
def check_nav_links() -> list[str]:
    """檢查 website\\ 下 HTML 的相對連結是否指向存在的檔案。"""
    problems: list[str] = []
    html_files = sorted(WEBSITE_DIR.glob("*.html")) if WEBSITE_DIR.exists() else []
    for f in html_files:
        html = f.read_text(encoding="utf-8")
        for href in re.findall(r'href\s*=\s*["\']([^"\']+)["\']', html, re.IGNORECASE):
            href = href.strip()
            # 僅檢查相對路徑連結（排除錨點、外鏈、協議、js/css/圖片資源）
            if (not href or href.startswith("#") or href.startswith("http")
                    or href.startswith("mailto:") or href.startswith("//")
                    or "://" in href):
                continue
            target = (WEBSITE_DIR / href).resolve()
            if not target.exists():
                problems.append(f"{f.name} → 斷裂連結: {href}")
    logger.info("導航連結檢查完成：%s 個問題", len(problems))
    return problems


# ------------------------------------------------------------
# 3) 空 semantic.json 掃描
# ------------------------------------------------------------
def scan_empty_semantic() -> list[str]:
    """掃描 research\\ 下所有 *semantic.json，回傳空檔（2 bytes 左右）清單。"""
    gaps = []
    if RESEARCH_DIR.exists():
        for p in sorted(RESEARCH_DIR.glob(EMPTY_SEMANTIC_PATTERN)):
            if p.stat().st_size <= EMPTY_SEMANTIC_MAX_BYTES:  # 2 bytes 左右（含空陣列/空物件）
                gaps.append(str(p))
    return gaps


def run() -> dict:
    """階段六入口：重建索引 + 導航檢查 + 空檔掃描。"""
    setup_logging()
    entries = parse_index_md()
    db_count = rebuild_references_database(entries) if entries else 0
    pi_count = rebuild_papers_index(entries) if entries else 0

    nav_problems = check_nav_links()
    gaps = scan_empty_semantic()

    if gaps:
        STAGING_DIR.mkdir(parents=True, exist_ok=True)
        SEMANTIC_GAPS_PATH.write_text(
            "# 空 semantic.json 待補清單\n\n" + "\n".join(f"- {g}" for g in gaps) + "\n",
            encoding="utf-8",
        )
        logger.warning("發現 %s 個空 semantic.json → %s", len(gaps), SEMANTIC_GAPS_PATH)

    logger.info("=== s6_consistency 完成：重建 %s/%s，導航問題 %s，空檔 %s ===",
                db_count, pi_count, len(nav_problems), len(gaps))
    return {
        "stage": "s6",
        "references_db": db_count,
        "papers_index": pi_count,
        "nav_problems": len(nav_problems),
        "empty_semantic": len(gaps),
        "nav_problem_list": nav_problems[:20],
        "gaps_file": str(SEMANTIC_GAPS_PATH) if gaps else "",
    }


if __name__ == "__main__":
    result = run()
    print(json.dumps(result, ensure_ascii=False, indent=2))
