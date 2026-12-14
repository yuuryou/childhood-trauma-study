# -*- coding: utf-8 -*-
"""
s1_search.py — 每月自動化 pipeline 階段一：文獻檢索

從 PubMed E-utilities 與 OpenAlex 檢索近 N 天內與 CPTSD / 童年創傷等
主題相關的新論文，合併去重後寫入 research\\monthly_new_papers.json。

輸出字段：pmid / doi / pmcid / title / authors / journal / pubdate / abstract
去重規則：以 doi 為唯一鍵；無 doi 的論文以 (title 小寫) 為備用鍵。

可獨立執行：python stages\\s1_search.py
"""
from __future__ import annotations

import json
import logging
import re
import sys
from datetime import date, timedelta
from pathlib import Path

import requests
import yaml

# ------------------------------------------------------------
# 路徑與日誌（基於專案根自動推導，不寫死絕對路徑）
# ------------------------------------------------------------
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
CONFIG_PATH = AUTOMATION_DIR / "config.yaml"
OUTPUT_PATH = RESEARCH_DIR / "monthly_new_papers.json"

logger = logging.getLogger("s1_search")


def setup_logging() -> None:
    """配置日誌輸出到 automation\\staging\\pipeline.log（重複調用安全）。"""
    STAGING_DIR.mkdir(parents=True, exist_ok=True)
    if not logger.handlers:
        handler = logging.FileHandler(STAGING_DIR / "pipeline.log", encoding="utf-8")
        handler.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
        logger.propagate = False  # 避免與 pipeline 根 logger 重複輸出
        # 同時輸出到控制台，方便獨立執行時觀察
        console = logging.StreamHandler(sys.stdout)
        console.setFormatter(logging.Formatter("[%(levelname)s] %(name)s: %(message)s"))
        logger.addHandler(console)


def load_config() -> dict:
    """載入 automation\\config.yaml。"""
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        return yaml.safe_load(f)


def build_window() -> tuple[date, date]:
    """依 config 的 date_window_days 計算檢索日期窗口（今天往前推 N 天）。"""
    cfg = load_config()
    days = int(cfg.get("date_window_days", 90))
    end = date.today()
    start = end - timedelta(days=days)
    return start, end


# ------------------------------------------------------------
# PubMed E-utilities
# ------------------------------------------------------------
def pubmed_esearch(cfg: dict, start: date, end: date) -> list[str]:
    """esearch：依關鍵詞組合 + 近 N 天過濾，回傳 PMID 列表（JSON 模式）。"""
    base = cfg["pubmed"]["base_url"]
    retmax = int(cfg["pubmed"]["esearch_retmax"])
    keywords = cfg["keywords"]
    # 關鍵詞以 OR 組合，並限定在 Title/Abstract 欄位
    term = " OR ".join(f'"{kw}"[Title/Abstract]' for kw in keywords)
    params = {
        "db": "pubmed",
        "term": term,
        "retmode": "json",
        "retmax": retmax,
        "datetype": "pdat",
        "mindate": start.strftime("%Y/%m/%d"),
        "maxdate": end.strftime("%Y/%m/%d"),
    }
    logger.info("PubMed esearch: %s", term)
    resp = requests.get(f"{base}/esearch.fcgi", params=params, timeout=int(cfg["download"]["request_timeout"]))
    resp.raise_for_status()
    data = resp.json()
    ids = data.get("esearchresult", {}).get("idlist", [])
    logger.info("PubMed esearch 命中 %s 篇", len(ids))
    return ids


def pubmed_esummary(cfg: dict, pmid_list: list[str]) -> dict:
    """esummary：批量取得 PubMed metadata（title/authors/journal/pubdate/doi）。"""
    base = cfg["pubmed"]["base_url"]
    batch = int(cfg["pubmed"]["esummary_batch"])
    results: dict[str, dict] = {}
    for i in range(0, len(pmid_list), batch):
        chunk = pmid_list[i : i + batch]
        params = {"db": "pubmed", "id": ",".join(chunk), "retmode": "json"}
        resp = requests.get(f"{base}/esummary.fcgi", params=params, timeout=int(cfg["download"]["request_timeout"]))
        resp.raise_for_status()
        doc = resp.json().get("result", {})
        for pid in chunk:
            item = doc.get(pid)
            if not item:
                continue
            authors = item.get("authors", [])
            author_names = [a.get("name", "") for a in authors]
            # 從 ArticleIds 提取 doi
            doi = ""
            for aid in item.get("articleids", []):
                if aid.get("idtype") == "doi":
                    doi = aid.get("value", "")
                    break
            results[pid] = {
                "pmid": pid,
                "title": item.get("title", ""),
                "authors": author_names,
                "journal": item.get("fulljournalname") or item.get("source", ""),
                "pubdate": item.get("pubdate", ""),
                "doi": doi,
            }
    logger.info("PubMed esummary 取得 %s 筆 metadata", len(results))
    return results


def pubmed_elink_pmc(cfg: dict, pmid_list: list[str]) -> dict[str, str]:
    """elink：dbfrom=pubmed & db=pmc，為每個 PMID 查找對應 PMC ID。"""
    base = cfg["pubmed"]["base_url"]
    mapping: dict[str, str] = {}
    for pid in pmid_list:
        params = {
            "dbfrom": "pubmed",
            "db": "pmc",
            "id": pid,
            "retmode": "json",
        }
        try:
            resp = requests.get(f"{base}/elink.fcgi", params=params, timeout=int(cfg["download"]["request_timeout"]))
            resp.raise_for_status()
            data = resp.json()
            linksets = data.get("linksets", [])
            for ls in linksets:
                for link in ls.get("linksetdbs", []):
                    for link_id in link.get("links", []):
                        mapping[pid] = f"PMC{link_id}"
        except Exception as exc:  # elink 失敗不影響主流程
            logger.warning("elink 查詢 PMID %s 失敗: %s", pid, exc)
    logger.info("PubMed elink 取得 %s 個 PMC ID", len(mapping))
    return mapping


# ------------------------------------------------------------
# OpenAlex
# ------------------------------------------------------------
def openalex_search(cfg: dict, start: date, end: date) -> list[dict]:
    """OpenAlex /works：依關鍵詞 + 發布日期過濾，回傳論文列表。"""
    base = cfg["openalex"]["base_url"]
    per_page = int(cfg["openalex"]["per_page"])
    mailto = cfg.get("email", "")
    all_works: list[dict] = []
    seen_work_ids: set[str] = set()

    for kw in cfg["keywords"]:
        params = {
            "search": kw,
            "filter": f"from_publication_date:{start.isoformat()},to_publication_date:{end.isoformat()}",
            "per-page": str(per_page),
            "mailto": mailto,
        }
        try:
            resp = requests.get(base, params=params, timeout=int(cfg["download"]["request_timeout"]))
            resp.raise_for_status()
            works = resp.json().get("results", [])
        except Exception as exc:
            logger.warning("OpenAlex 關鍵詞 %s 查詢失敗: %s", kw, exc)
            continue

        for w in works:
            wid = w.get("id", "")
            if wid in seen_work_ids:
                continue
            seen_work_ids.add(wid)
            all_works.append(w)
        logger.info("OpenAlex 關鍵詞「%s」新增 %s 篇", kw, len(works))

    logger.info("OpenAlex 合併去重後共 %s 篇", len(all_works))
    return all_works


def openalex_normalize(work: dict) -> dict:
    """將單篇 OpenAlex work 轉為統一輸出結構。"""
    # 還原 abstract_inverted_index → 純文本
    abstract = ""
    inv = work.get("abstract_inverted_index") or {}
    if inv:
        positions: list[tuple[int, str]] = []
        for word, idxs in inv.items():
            for idx in idxs:
                positions.append((idx, word))
        positions.sort()
        abstract = " ".join(w for _, w in positions)

    authors = []
    for au in work.get("authorships", []) or []:
        name = (au.get("author") or {}).get("display_name", "")
        if name:
            authors.append(name)

    pubdate = work.get("publication_date", "")
    doi = (work.get("doi") or "").replace("https://doi.org/", "")

    return {
        "pmid": "",
        "doi": doi,
        "pmcid": "",
        "title": work.get("title", ""),
        "authors": authors,
        "journal": ((work.get("primary_location") or {}).get("source") or {}).get("display_name", ""),
        "pubdate": pubdate,
        "abstract": abstract,
    }


# ------------------------------------------------------------
# 合併與輸出
# ------------------------------------------------------------
def merge_papers(pubmed_papers: list[dict], openalex_papers: list[dict]) -> list[dict]:
    """按 doi（或 title）去重合併 PubMed 與 OpenAlex 結果。"""
    merged: dict[str, dict] = {}

    def key_of(p: dict) -> str:
        return (p.get("doi") or "").strip().lower() or (p.get("title") or "").strip().lower()

    for p in pubmed_papers + openalex_papers:
        k = key_of(p)
        if not k:
            continue
        if k not in merged:
            merged[k] = p
        else:
            # 已存在則補齊缺失欄位（如 PubMed 補 pmcid，OpenAlex 補 pmid）
            for field in ("pmid", "doi", "pmcid", "abstract"):
                if not merged[k].get(field) and p.get(field):
                    merged[k][field] = p[field]
    return list(merged.values())


def run() -> dict:
    """階段一入口：執行檢索並輸出 monthly_new_papers.json。"""
    setup_logging()
    cfg = load_config()
    start, end = build_window()
    logger.info("=== s1_search 開始，窗口 %s ~ %s ===", start, end)

    # 1) PubMed
    pmid_list = pubmed_esearch(cfg, start, end)
    summaries = pubmed_esummary(cfg, pmid_list) if pmid_list else {}
    pmc_map = pubmed_elink_pmc(cfg, pmid_list) if pmid_list else {}
    pubmed_papers: list[dict] = []
    for pid, s in summaries.items():
        s["pmcid"] = pmc_map.get(pid, "")
        s["abstract"] = ""  # esummary 不含摘要；摘要由後續 s3 前的 LLM 萃取階段補齊
        pubmed_papers.append(s)

    # 2) OpenAlex
    openalex_works = openalex_search(cfg, start, end)
    openalex_papers = [openalex_normalize(w) for w in openalex_works]

    # 3) 合併去重並輸出
    papers = merge_papers(pubmed_papers, openalex_papers)
    papers.sort(key=lambda p: p.get("pubdate") or "", reverse=True)
    RESEARCH_DIR.mkdir(parents=True, exist_ok=True)
    with open(OUTPUT_PATH, "w", encoding="utf-8") as f:
        json.dump(papers, f, ensure_ascii=False, indent=2)

    logger.info("=== s1_search 完成：共 %s 篇（PubMed %s / OpenAlex %s）→ %s ===",
                len(papers), len(pubmed_papers), len(openalex_papers), OUTPUT_PATH)
    return {"stage": "s1", "papers": len(papers), "output": str(OUTPUT_PATH)}


if __name__ == "__main__":
    result = run()
    print(json.dumps(result, ensure_ascii=False, indent=2))
