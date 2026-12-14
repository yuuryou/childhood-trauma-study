# -*- coding: utf-8 -*-
"""
s2_download.py — 每月自動化 pipeline 階段二：論文 PDF 下載

對 s1 產生的 monthly_new_papers.json 中每篇論文依序嘗試三層來源：
  ① Unpaywall   → https://api.unpaywall.org/v2/{doi}?email=...（best_oa_location.url_for_pdf）
  ② PMC OA      → https://www.ncbi.nlm.nih.gov/pmc/articles/PMC{id}/pdf/（驗證響應為 PDF）
  ③ DOI 直連    → https://doi.org/{doi}（Accept: application/pdf，驗證 content-type 含 pdf）

下載到 papers\\ 目錄，命名：ace_{三位自增序號}_{第一作者姓}_{年份}.pdf
並更新 download_progress.json（status: downloaded/paywalled/failed + reason + url + doi，
保留既有條目不覆蓋）。

可獨立執行：python stages\\s2_download.py
"""
from __future__ import annotations

import json
import logging
import re
import sys
from pathlib import Path

import requests
import yaml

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
PAPERS_DIR = PROJECT_ROOT / "papers"
CONFIG_PATH = AUTOMATION_DIR / "config.yaml"
NEW_PAPERS_PATH = RESEARCH_DIR / "monthly_new_papers.json"
PROGRESS_PATH = RESEARCH_DIR / "download_progress.json"

logger = logging.getLogger("s2_download")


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


def load_config() -> dict:
    """載入 automation\\config.yaml。"""
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def load_new_papers() -> list[dict]:
    """讀取 s1 產生的新論文清單；不存在則返回空列表。"""
    if not NEW_PAPERS_PATH.exists():
        logger.warning("未找到 %s，跳過下載", NEW_PAPERS_PATH)
        return []
    with open(NEW_PAPERS_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def load_progress() -> list[dict]:
    """讀取 download_progress.json；不存在則初始化為空列表。"""
    if not PROGRESS_PATH.exists():
        return []
    with open(PROGRESS_PATH, "r", encoding="utf-8") as f:
        data = json.load(f)
    return data if isinstance(data, list) else []


def save_progress(progress: list[dict]) -> None:
    """寫回 download_progress.json（保留既有條目）。"""
    with open(PROGRESS_PATH, "w", encoding="utf-8") as f:
        json.dump(progress, f, ensure_ascii=False, indent=2)


def next_sequence() -> int:
    """掃描 papers\\ 下 ace_xxx_ 文件，回傳下一個三位自增序號（1-based）。"""
    if not PAPERS_DIR.exists():
        return 1
    max_seq = 0
    for p in PAPERS_DIR.glob("ace_*_*.pdf"):
        m = re.match(r"ace_(\d{3})_", p.name)
        if m:
            max_seq = max(max_seq, int(m.group(1)))
    return max_seq + 1


def first_author_surname(authors) -> str:
    """從 authors 列表提取第一作者姓氏（用於文件命名），失敗回傳 'unknown'。

    支援三種常見格式：
      - "Smith, J."（姓, 名首字母）→ Smith
      - "Paolini M"（姓 名首字母）→ Paolini
      - "Xiaoqiang Xiao"（名 姓）   → Xiao
    """
    if not authors:
        return "unknown"
    first = str(authors[0]).strip()
    # 逗號格式：取逗號前為姓
    if "," in first:
        first = first.split(",")[0].strip()
    parts = first.split()
    if len(parts) >= 2 and re.fullmatch(r"[A-Z]\.?", parts[-1]):
        # 最後一個 token 是單個大寫首字母 → 視為名首字母，姓在前
        surname = parts[0]
    else:
        surname = parts[-1] if parts else first
    # 去除不適合作檔名的字符
    surname = re.sub(r"[^A-Za-z\u4e00-\u9fff-]", "", surname)
    return surname or "unknown"


def extract_year(pubdate: str) -> str:
    """從 pubdate（如 2026-08-01 / 2026 Aug）提取 4 位年份，兜底為當前年份。"""
    m = re.search(r"(19|20)\d{2}", pubdate or "")
    return m.group(0) if m else str(date.today().year)


def make_filename(seq: int, authors, pubdate: str) -> str:
    """組裝檔案名 ace_{三位序號}_{作者姓}_{年份}.pdf。"""
    surname = first_author_surname(authors)
    year = extract_year(pubdate)
    return f"ace_{seq:03d}_{surname}_{year}.pdf"


def http_get_pdf(url: str, cfg: dict, headers: dict | None = None) -> tuple[bool, bytes, str]:
    """通用 PDF 下載：驗證響應為 PDF，回傳 (成功, 內容, 失敗原因)。"""
    timeout = int(cfg["download"]["request_timeout"])
    min_bytes = int(cfg["download"]["min_pdf_bytes"])
    hdrs = {"User-Agent": "Mozilla/5.0 (childhood-trauma-monthly-pipeline)"}
    if headers:
        hdrs.update(headers)
    try:
        resp = requests.get(url, headers=hdrs, timeout=timeout, allow_redirects=True)
        resp.raise_for_status()
    except Exception as exc:
        return False, b"", f"HTTP 請求失敗: {exc}"

    ctype = resp.headers.get("Content-Type", "").lower()
    data = resp.content
    # 驗證 PDF：content-type 含 pdf，或內容以 %PDF 開頭
    if "pdf" not in ctype and not data[:5].startswith(b"%PDF-"):
        return False, b"", f"響應非 PDF（content-type={ctype or '未知'}）"
    if len(data) < min_bytes:
        return False, b"", f"檔案過小（{len(data)} bytes < {min_bytes}）"
    return True, data, ""


def download_unpaywall(doi: str, cfg: dict) -> tuple[bool, bytes, str, str]:
    """來源①：Unpaywall best_oa_location.url_for_pdf。"""
    if not doi:
        return False, b"", "無 DOI，無法使用 Unpaywall", ""
    email = cfg.get("email", "")
    url = f"https://api.unpaywall.org/v2/{doi}"
    try:
        resp = requests.get(url, params={"email": email}, timeout=int(cfg["download"]["request_timeout"]))
        resp.raise_for_status()
        data = resp.json()
    except Exception as exc:
        return False, b"", f"Unpaywall API 失敗: {exc}", url
    loc = data.get("best_oa_location") or {}
    pdf_url = loc.get("url_for_pdf") or ""
    if not pdf_url:
        return False, b"", "Unpaywall 無 OA PDF 連結", url
    ok, content, reason = http_get_pdf(pdf_url, cfg)
    return ok, content, reason, pdf_url


def download_pmc(pmcid: str, cfg: dict) -> tuple[bool, bytes, str, str]:
    """來源②：PMC OA PDF（https://www.ncbi.nlm.nih.gov/pmc/articles/PMC{id}/pdf/）。"""
    if not pmcid:
        return False, b"", "無 PMC ID，無法使用 PMC OA", ""
    pdf_url = f"https://www.ncbi.nlm.nih.gov/pmc/articles/{pmcid}/pdf/"
    return http_get_pdf(pdf_url, cfg)


def download_doi_direct(doi: str, cfg: dict) -> tuple[bool, bytes, str, str]:
    """來源③：DOI 直連（https://doi.org/{doi}，Accept: application/pdf）。"""
    if not doi:
        return False, b"", "無 DOI，無法直連", ""
    url = f"https://doi.org/{doi}"
    ok, content, reason = http_get_pdf(url, cfg, headers={"Accept": "application/pdf"})
    return ok, content, reason, url


def download_one(paper: dict, cfg: dict, seq: int) -> dict:
    """依序嘗試三層來源下載單篇論文，回傳進度記錄字段。"""
    doi = paper.get("doi", "")
    pmcid = paper.get("pmcid", "")
    fname = make_filename(seq, paper.get("authors", []), paper.get("pubdate", ""))
    target = PAPERS_DIR / fname

    # 若目標檔案已存在則直接跳過（避免重複下載）
    if target.exists():
        logger.info("檔案已存在，跳過: %s", fname)
        return {"status": "downloaded", "reason": "檔案已存在", "url": "", "file_path": str(target)}

    attempts = [
        ("unpaywall", lambda: download_unpaywall(doi, cfg)),
        ("pmc", lambda: download_pmc(pmcid, cfg)),
        ("doi_direct", lambda: download_doi_direct(doi, cfg)),
    ]
    for name, func in attempts:
        ok, content, reason, src_url = func()
        if ok:
            PAPERS_DIR.mkdir(parents=True, exist_ok=True)
            target.write_bytes(content)
            logger.info("下載成功 [%s] %s ← %s", name, fname, src_url)
            return {"status": "downloaded", "reason": f"來源: {name}", "url": src_url, "file_path": str(target)}
        logger.debug("來源 %s 失敗: %s", name, reason)

    # 三層皆失敗：依 doi 是否為空區分 paywalled / failed
    final_reason = f"三層下載均失敗（unpaywall/pmc/doi_direct）"
    if not doi and not pmcid:
        status = "failed"
        final_reason = "無 DOI 且無 PMC ID，無可用來源"
    else:
        status = "paywalled"
    logger.warning("%s: %s", status, final_reason)
    return {"status": status, "reason": final_reason, "url": "", "file_path": ""}


def run() -> dict:
    """階段二入口：逐篇下載並更新 download_progress.json。"""
    setup_logging()
    cfg = load_config()
    papers = load_new_papers()
    if not papers:
        return {"stage": "s2", "downloaded": 0, "paywalled": 0, "failed": 0, "skipped": 0}

    progress = load_progress()
    existing_dois = {str(p.get("doi", "")).strip().lower() for p in progress if p.get("doi")}
    max_limit = int(cfg["download"]["max_papers_per_run"])

    stats = {"downloaded": 0, "paywalled": 0, "failed": 0, "skipped": 0}
    seq = next_sequence()
    processed = 0

    for paper in papers:
        doi = paper.get("doi", "")
        # 既有條目不覆蓋：doi 已存在於 progress 則跳過
        if doi and doi.strip().lower() in existing_dois:
            stats["skipped"] += 1
            logger.info("doi 已存在於進度檔，保留原條目: %s", doi)
            continue

        # 超過本次下載上限，其餘記為 skipped
        if processed >= max_limit:
            stats["skipped"] += 1
            continue

        rec = download_one(paper, cfg, seq)
        seq += 1
        processed += 1
        stats[rec["status"]] = stats.get(rec["status"], 0) + 1

        # 組裝進度條目（沿用既有結構並擴充 url 字段；id 取既有最大值 +1）
        max_id = max((int(p.get("id", 0)) for p in progress if str(p.get("id", "")).isdigit()), default=0)
        progress.append({
            "id": max_id + 1,
            "title": paper.get("title", ""),
            "year": extract_year(paper.get("pubdate", "")),
            "direction": "monthly_auto",
            "status": rec["status"],
            "file_path": rec.get("file_path", ""),
            "reason": rec.get("reason", ""),
            "url": rec.get("url", ""),
            "doi": doi,
        })

    save_progress(progress)
    logger.info("=== s2_download 完成：%s ===", stats)
    return {"stage": "s2", **stats}


if __name__ == "__main__":
    result = run()
    print(json.dumps(result, ensure_ascii=False, indent=2))
