# -*- coding: utf-8 -*-
"""
s5_ux.py — 每月自動化 pipeline 階段五：靜態 UX 檢查與安全修復

對 website\\ 下所有 .html 執行靜態品質檢查，可安全自動修復項直接修復，
其餘問題寫入 automation\\staging\\ux_report.md。

檢查項：
  1. img 缺少 alt 屬性            → 自動修復（補 alt=""）
  2. 缺少 meta description        → 自動修復（以頁面標題生成預設描述）
  3. html lang 屬性缺失/錯誤      → 缺失時自動補 zh-TW；值錯誤僅標記
  4. 頁內錨點斷裂（#xxx 無對應 id）→ 僅標記
  5. 重複 id                      → 僅標記
  6. 琥珀金 #f0a040 與背景色對比度 → 僅標記（低於 4.5:1 列出）

可獨立執行：python stages\\s5_ux.py
"""
from __future__ import annotations

import json
import logging
import re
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
WEBSITE_DIR = PROJECT_ROOT / "website"
UX_REPORT_PATH = STAGING_DIR / "ux_report.md"

# 琥珀金與檢查用背景色
ACCENT_HEX = "#f0a040"
DEFAULT_BG_HEX = "#0a0e1a"  # site-enhancements.css 中 html 預設背景

logger = logging.getLogger("s5_ux")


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
# 對比度計算（WCAG 相對亮度公式）
# ------------------------------------------------------------
def hex_to_rgb(hex_str: str) -> tuple[int, int, int] | None:
    """解析 #rgb / #rrggbb 為 (r, g, b)。"""
    m = re.fullmatch(r"#([0-9a-fA-F]{6}|[0-9a-fA-F]{3})", hex_str.strip())
    if not m:
        return None
    v = m.group(1)
    if len(v) == 3:
        v = "".join(c * 2 for c in v)
    return tuple(int(v[i : i + 2], 16) for i in (0, 2, 4))  # type: ignore[return-value]


def relative_luminance(rgb: tuple[int, int, int]) -> float:
    """計算 sRGB 相對亮度（0~1）。"""
    def chan(c: int) -> float:
        c = c / 255.0
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4

    r, g, b = map(chan, rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast_ratio(hex_a: str, hex_b: str) -> float | None:
    """計算兩色對比度（1~21），解析失敗返回 None。"""
    ra, rb = hex_to_rgb(hex_a), hex_to_rgb(hex_b)
    if not ra or not rb:
        return None
    la, lb = relative_luminance(ra), relative_luminance(rb)
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


def detect_background_color(html: str) -> str:
    """粗略提取頁面背景色（html/body 的 CSS 背景色），找不到用默認值。"""
    # 匹配內聯 <style> 中 html/body 的 background-color 或 background: ... #hex
    for selector in ("html", "body"):
        pat = re.compile(
            selector + r"\s*\{[^}]*?background(?:-color)?\s*:\s*[^;]*?(#[0-9a-fA-F]{3,6})",
            re.IGNORECASE | re.DOTALL,
        )
        m = pat.search(html)
        if m:
            return m.group(1)
    return DEFAULT_BG_HEX


# ------------------------------------------------------------
# 檢查與安全修復
# ------------------------------------------------------------
def check_and_fix(html: str) -> tuple[str, dict]:
    """
    對單個 HTML 執行檢查與安全修復。
    返回 (修復後 html, 問題清單 dict)。
    """
    issues: dict[str, list] = {
        "img_missing_alt": [],
        "missing_meta_desc": [],
        "lang_error": [],
        "broken_anchor": [],
        "duplicate_id": [],
        "low_contrast": [],
    }
    changed = False

    # 1) img 缺 alt → 自動修復
    img_pat = re.compile(r"<img\b(?![^>]*\balt\s*=)[^>]*>", re.IGNORECASE)

    def fix_img(m: re.Match) -> str:
        """在 <img> 標籤結尾前插入 alt=""（兼容 /> 與 > 兩種結尾）。"""
        nonlocal changed
        changed = True
        tag = m.group(0)
        if tag.rstrip().endswith("/>"):
            head = tag.rstrip()[:-2]
            return head + ' alt="" />'
        return tag[:-1] + ' alt=""' + tag[-1]

    fixed_imgs = len(img_pat.findall(html))
    html = img_pat.sub(fix_img, html)
    issues["img_missing_alt"] = [f"已自動修復缺 alt 的 <img> 共 {fixed_imgs} 個"] if fixed_imgs else []

    # 2) meta description 缺失 → 自動修復
    if not re.search(r'<meta\b[^>]*\bname\s*=\s*["\']description["\']', html, re.IGNORECASE):
        title_m = re.search(r"<title[^>]*>([^<]*)</title>", html, re.IGNORECASE)
        title = title_m.group(1).strip() if title_m else "Childhood Trauma Study"
        desc = f"{title} - 每月自動化更新補充說明"
        # 插入到 </head> 前
        if "</head>" in html.lower():
            idx = html.lower().index("</head>")
            html = html[:idx] + f'    <meta name="description" content="{desc}" />\n' + html[idx:]
            changed = True
            issues["missing_meta_desc"].append("已自動補上 meta description")
        else:
            issues["missing_meta_desc"].append("找不到 </head>，無法自動修復")

    # 3) lang 屬性檢查
    lang_m = re.search(r"<html\b[^>]*\blang\s*=\s*[\"']([^\"']*)[\"']", html, re.IGNORECASE)
    if not lang_m:
        # 缺失時補上預設 zh-TW（安全修復）
        if re.search(r"<html\b", html, re.IGNORECASE):
            def fix_lang(m2: re.Match) -> str:
                nonlocal changed
                changed = True
                return m2.group(0)[:-1] + ' lang="zh-TW"' + m2.group(0)[-1]
            html = re.sub(r"<html\b[^>]*>", lambda m2: m2.group(0)[:-1] + ' lang="zh-TW"' + m2.group(0)[-1], html, count=1, flags=re.IGNORECASE)
        issues["lang_error"].append("html 缺少 lang 屬性，已自動補 zh-TW")
    elif lang_m.group(1).strip().lower() not in ("en", "zh", "zh-tw", "zh-hant", "zh-cn", "zh-hans"):
        issues["lang_error"].append(f"lang 屬性值異常: {lang_m.group(1)}")

    # 4) 頁內錨點斷裂
    ids = set(re.findall(r'\bid\s*=\s*["\']([^"\']+)["\']', html, re.IGNORECASE))
    for href in re.findall(r'href\s*=\s*["\']#([^"\'#]+)["\']', html):
        if href and href not in ids:
            issues["broken_anchor"].append(f"#{href} 無對應 id")

    # 5) 重複 id
    id_count: dict[str, int] = {}
    for i in re.findall(r'\bid\s*=\s*["\']([^"\']+)["\']', html, re.IGNORECASE):
        id_count[i] = id_count.get(i, 0) + 1
    issues["duplicate_id"] = [f"id={k} 出現 {v} 次" for k, v in id_count.items() if v > 1]

    # 6) 對比度檢查（琥珀金 vs 背景色）
    bg = detect_background_color(html)
    ratio = contrast_ratio(ACCENT_HEX, bg)
    if ratio is not None and ratio < 4.5:
        issues["low_contrast"].append(
            f"琥珀金 {ACCENT_HEX} 對背景 {bg} 對比度 {ratio:.2f}:1（低於 4.5:1，建議加深琥珀金或調亮背景）"
        )
    elif ratio is not None:
        issues["low_contrast"].append(
            f"琥珀金 {ACCENT_HEX} 對背景 {bg} 對比度 {ratio:.2f}:1（達標）"
        )
    else:
        issues["low_contrast"].append(f"背景色解析失敗（{bg}），跳過對比度檢查")

    return html, issues


def render_report(file_reports: list[dict]) -> str:
    """生成 ux_report.md。"""
    lines = [
        "# UX 靜態檢查報告",
        "",
        f"- 生成日期：{date.today().isoformat()}",
        f"- 檢查範圍：website\\ 下所有 .html（共 {len(file_reports)} 個）",
        f"- 琥珀金基準色：{ACCENT_HEX}（達標門檻 4.5:1）",
        "",
        "---",
        "",
    ]
    for fr in file_reports:
        lines.append(f"## {fr['file']}")
        lines.append("")
        lines.append(f"- 修復動作：{'有' if fr['changed'] else '無'}")
        lines.append("")
        total = 0
        for key, items in fr["issues"].items():
            if items:
                total += len(items)
                lines.append(f"### {key}（{len(items)}）")
                lines.append("")
                for it in items:
                    lines.append(f"- {it}")
                lines.append("")
        if total == 0:
            lines.append("_未發現問題。_")
            lines.append("")
        lines.append("---")
        lines.append("")
    return "\n".join(lines)


def run() -> dict:
    """階段五入口：掃描並修復 website\\ 下所有 HTML。"""
    setup_logging()
    html_files = sorted(WEBSITE_DIR.glob("*.html")) if WEBSITE_DIR.exists() else []
    if not html_files:
        logger.warning("website\\ 下無 HTML 文件，跳過 s5_ux")
        return {"stage": "s5", "checked": 0, "fixed": 0, "report": str(UX_REPORT_PATH)}

    STAGING_DIR.mkdir(parents=True, exist_ok=True)
    file_reports = []
    total_fixed = 0
    for f in html_files:
        html = f.read_text(encoding="utf-8")
        new_html, issues = check_and_fix(html)
        changed = new_html != html
        if changed:
            f.write_text(new_html, encoding="utf-8")
            total_fixed += 1
        file_reports.append({"file": f.name, "changed": changed, "issues": issues})
        logger.info("檢查 %s（%s）", f.name, "已修復" if changed else "未變更")

    UX_REPORT_PATH.write_text(render_report(file_reports), encoding="utf-8")
    logger.info("=== s5_ux 完成：檢查 %s 個，修復 %s 個 → %s ===",
                len(html_files), total_fixed, UX_REPORT_PATH)
    return {"stage": "s5", "checked": len(html_files), "fixed": total_fixed, "report": str(UX_REPORT_PATH)}


if __name__ == "__main__":
    result = run()
    print(json.dumps(result, ensure_ascii=False, indent=2))
