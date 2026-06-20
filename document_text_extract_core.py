# document_text_extract_core.py
# -*- coding: utf-8 -*-
"""Word / Excel / PDF / txt の文字抽出処理。"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, asdict
from datetime import datetime
from pathlib import Path
from typing import Any

try:
    from docx import Document
except Exception:  # pragma: no cover
    Document = None  # type: ignore

try:
    from openpyxl import load_workbook
except Exception:  # pragma: no cover
    load_workbook = None  # type: ignore

try:
    from pypdf import PdfReader
except Exception:  # pragma: no cover
    PdfReader = None  # type: ignore


DOCUMENT_EXTENSIONS = {".docx", ".xlsx", ".pdf"}
TEXT_EXTENSIONS = {".txt", ".md"}

EXCLUDE_TEXT_NAMES = {
    "固有名詞.txt",
    "_UPLOAD_DONE.txt",
    "_error.txt",
    "処理結果.json",
    "process_result.json",
    "文字抽出できなかったファイル.json",
    "AIへの指示.txt",
    "要約指示.txt",
    "使用したAIへの指示.txt",
    "依頼情報.json",
    "request_info.json",
}


@dataclass
class ExtractionWarning:
    ファイル名: str
    種別: str
    理由: str
    処理: str


@dataclass
class ExtractionResult:
    extracted_text_files: list[str]
    combined_text_file: str | None
    warnings: list[ExtractionWarning]
    source_count: int


def safe_filename(stem: str) -> str:
    for ch in ['\\', '/', ':', '*', '?', '"', '<', '>', '|']:
        stem = stem.replace(ch, '_')
    return stem.strip() or "file"


def unique_path(path: Path) -> Path:
    if not path.exists():
        return path
    i = 2
    while True:
        candidate = path.with_name(f"{path.stem}_{i}{path.suffix}")
        if not candidate.exists():
            return candidate
        i += 1


def read_text_lossy(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8-sig", errors="replace")
    except Exception:
        return path.read_text(encoding="cp932", errors="replace")


def is_user_text_source(path: Path) -> bool:
    """
    ユーザーが登録した txt/md だけを要約材料にする。

    注意:
    「議事録」「要約」などの文字を含むファイル名でも、
    ユーザーが投入した資料であれば処理対象にする。
    """
    if not path.is_file() or path.suffix.lower() not in TEXT_EXTENSIONS:
        return False

    # システムが作る内部ファイルは除外
    if path.name.startswith("_"):
        return False

    # 固有名詞・AI指示・処理結果などは本文として扱わない
    if path.name in EXCLUDE_TEXT_NAMES:
        return False

    # 念のため、生成済みの文字起こし結果は再入力しない
    if path.name.endswith("_文字起こし結果.txt"):
        return False

    if path.name.endswith("_ERROR.txt"):
        return False

    return True


def natural_key(path: Path):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", path.name)]


def markdown_table(rows: list[list[str]]) -> str:
    if not rows:
        return ""
    max_cols = max(len(r) for r in rows)
    norm = [(r + [""] * (max_cols - len(r))) for r in rows]
    header = norm[0]
    lines = ["| " + " | ".join(_escape_md(c) for c in header) + " |"]
    lines.append("| " + " | ".join(["---"] * max_cols) + " |")
    for row in norm[1:]:
        lines.append("| " + " | ".join(_escape_md(c) for c in row) + " |")
    return "\n".join(lines)


def _escape_md(value: Any) -> str:
    text = "" if value is None else str(value)
    text = text.replace("\r", " ").replace("\n", " ").replace("|", "｜")
    return text.strip()


def extract_docx(path: Path, config: dict) -> tuple[str, list[ExtractionWarning]]:
    warnings: list[ExtractionWarning] = []
    if Document is None:
        raise RuntimeError("python-docx がインストールされていません。")

    doc = Document(str(path))
    lines: list[str] = [f"# Word抽出: {path.name}", ""]

    para_count = 0
    for para in doc.paragraphs:
        text = (para.text or "").strip()
        if text:
            para_count += 1
            lines.append(text)
            lines.append("")

    if bool(config.get("word_extract_tables_as_markdown", True)):
        for t_idx, table in enumerate(doc.tables, start=1):
            rows: list[list[str]] = []
            for row in table.rows:
                rows.append([cell.text.strip() for cell in row.cells])
            if rows:
                lines.append(f"## 表{t_idx}")
                lines.append(markdown_table(rows))
                lines.append("")
    else:
        if doc.tables:
            warnings.append(ExtractionWarning(path.name, "Word", "Word表のMarkdown抽出が無効です。", "表は抽出対象から除外"))

    if para_count == 0 and not doc.tables:
        warnings.append(ExtractionWarning(path.name, "Word", "本文・表を抽出できませんでした。", "要約対象から除外の可能性あり"))

    return "\n".join(lines).strip(), warnings


def cell_to_text(value: Any, max_chars: int) -> str:
    if value is None:
        return ""
    text = str(value).strip()
    text = text.replace("\r", " ").replace("\n", " ")
    if len(text) > max_chars:
        return text[:max_chars] + "…（セル文字数上限により省略）"
    return text


def trim_empty_edges(rows: list[list[str]]) -> list[list[str]]:
    # 空の末尾行を削る
    while rows and not any(c.strip() for c in rows[-1]):
        rows.pop()
    if not rows:
        return []
    max_cols = max(len(r) for r in rows)
    # 空の末尾列を削る
    last_nonempty = -1
    for c in range(max_cols):
        if any(c < len(r) and r[c].strip() for r in rows):
            last_nonempty = c
    if last_nonempty < 0:
        return []
    return [r[: last_nonempty + 1] for r in rows]


def extract_xlsx(path: Path, config: dict) -> tuple[str, list[ExtractionWarning]]:
    warnings: list[ExtractionWarning] = []
    if load_workbook is None:
        raise RuntimeError("openpyxl がインストールされていません。")

    max_sheets = int(config.get("excel_max_sheets_per_book", 30))
    max_rows = int(config.get("excel_max_rows_per_sheet", 2000))
    max_cols = int(config.get("excel_max_cols_per_sheet", 80))
    max_cells_sheet = int(config.get("excel_max_cells_per_sheet", 80000))
    max_cells_book = int(config.get("excel_max_total_cells_per_book", 200000))
    max_cell_chars = int(config.get("excel_max_cell_chars", 1000))
    include_hidden = bool(config.get("excel_include_hidden_sheets", False))

    wb = load_workbook(str(path), read_only=True, data_only=True)
    lines: list[str] = [f"# Excel抽出: {path.name}", ""]
    total_cells = 0
    processed_sheets = 0

    for ws in wb.worksheets:
        if processed_sheets >= max_sheets:
            warnings.append(ExtractionWarning(path.name, "Excel", f"シート数が上限{max_sheets}を超えました。", "上限以降のシートは省略"))
            break
        if not include_hidden and getattr(ws, "sheet_state", "visible") != "visible":
            warnings.append(ExtractionWarning(path.name, "Excel", f"非表示シート「{ws.title}」は抽出対象外です。", "省略"))
            continue

        sheet_rows_limit = min(max_rows, ws.max_row or 0)
        sheet_cols_limit = min(max_cols, ws.max_column or 0)
        if sheet_rows_limit <= 0 or sheet_cols_limit <= 0:
            continue
        if sheet_rows_limit * sheet_cols_limit > max_cells_sheet:
            allowed_rows = max(1, max_cells_sheet // max(1, sheet_cols_limit))
            warnings.append(ExtractionWarning(path.name, "Excel", f"シート「{ws.title}」が1シートセル上限{max_cells_sheet}を超えたため、{allowed_rows}行まで抽出しました。", "一部抽出"))
            sheet_rows_limit = min(sheet_rows_limit, allowed_rows)
        if total_cells + sheet_rows_limit * sheet_cols_limit > max_cells_book:
            remaining = max_cells_book - total_cells
            if remaining <= 0:
                warnings.append(ExtractionWarning(path.name, "Excel", f"ブック全体セル上限{max_cells_book}に到達しました。", "以降のシートは省略"))
                break
            allowed_rows = max(1, remaining // max(1, sheet_cols_limit))
            warnings.append(ExtractionWarning(path.name, "Excel", f"ブック全体セル上限{max_cells_book}に近いため、シート「{ws.title}」は{allowed_rows}行まで抽出しました。", "一部抽出"))
            sheet_rows_limit = min(sheet_rows_limit, allowed_rows)

        rows: list[list[str]] = []
        for row in ws.iter_rows(min_row=1, max_row=sheet_rows_limit, min_col=1, max_col=sheet_cols_limit, values_only=True):
            rows.append([cell_to_text(v, max_cell_chars) for v in row])
        rows = trim_empty_edges(rows)
        if rows:
            processed_sheets += 1
            total_cells += sheet_rows_limit * sheet_cols_limit
            lines.append(f"## シート: {ws.title}")
            lines.append(markdown_table(rows))
            lines.append("")

        if (ws.max_row or 0) > max_rows or (ws.max_column or 0) > max_cols:
            warnings.append(ExtractionWarning(path.name, "Excel", f"シート「{ws.title}」は行列上限（{max_rows}行・{max_cols}列）により一部のみ抽出しました。", "一部抽出"))

    try:
        wb.close()
    except Exception:
        pass

    if processed_sheets == 0:
        warnings.append(ExtractionWarning(path.name, "Excel", "抽出できるシートがありませんでした。", "要約対象から除外の可能性あり"))

    return "\n".join(lines).strip(), warnings


def extract_pdf(path: Path, config: dict) -> tuple[str, list[ExtractionWarning]]:
    warnings: list[ExtractionWarning] = []
    if PdfReader is None:
        raise RuntimeError("pypdf がインストールされていません。")

    min_chars = int(config.get("pdf_min_extracted_chars", 100))
    reader = PdfReader(str(path))
    pages: list[str] = []
    for idx, page in enumerate(reader.pages, start=1):
        try:
            text = page.extract_text() or ""
        except Exception:
            text = ""
        if text.strip():
            pages.append(f"## ページ{idx}\n{text.strip()}")
    joined = "\n\n".join(pages).strip()

    if len(joined) < min_chars:
        warnings.append(ExtractionWarning(path.name, "PDF", "PDFから十分なテキストを抽出できませんでした。スキャンPDFまたは画像PDFの可能性があります。", "要約対象から除外"))
        return "", warnings

    return f"# PDF抽出: {path.name}\n\n{joined}", warnings


def write_warning_report(meeting_dir: Path, warnings: list[ExtractionWarning]) -> str | None:
    if not warnings:
        return None
    data = {
        "作成日時": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "対象フォルダー": meeting_dir.name,
        "抽出できなかったファイル": [asdict(w) for w in warnings],
    }
    path = meeting_dir / "文字抽出できなかったファイル.json"
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return path.name


def extract_documents_to_folder(meeting_dir: Path, config: dict) -> ExtractionResult:
    out_dir = meeting_dir / "_抽出テキスト"
    out_dir.mkdir(exist_ok=True)

    warnings: list[ExtractionWarning] = []
    extracted_files: list[str] = []
    parts: list[tuple[str, str]] = []

    source_files = sorted([p for p in meeting_dir.iterdir() if p.is_file() and p.suffix.lower() in DOCUMENT_EXTENSIONS], key=natural_key)
    for src in source_files:
        try:
            if src.suffix.lower() == ".docx":
                text, ws = extract_docx(src, config)
                ext_label = "docx"
            elif src.suffix.lower() == ".xlsx":
                text, ws = extract_xlsx(src, config)
                ext_label = "xlsx"
            elif src.suffix.lower() == ".pdf":
                text, ws = extract_pdf(src, config)
                ext_label = "pdf"
            else:
                continue
            warnings.extend(ws)
            if text.strip():
                out_path = unique_path(out_dir / f"{safe_filename(src.stem)}_{ext_label}_抽出.txt")
                out_path.write_text(text, encoding="utf-8", newline="\n")
                extracted_files.append(str(out_path.relative_to(meeting_dir)))
                parts.append((src.name, text))
        except Exception as e:
            warnings.append(ExtractionWarning(src.name, src.suffix.lower().lstrip("."), f"文字抽出中にエラーが発生しました: {type(e).__name__}: {e}", "要約対象から除外"))

    combined_name: str | None = None
    if parts:
        combined = out_dir / "_all_資料抽出テキスト.txt"
        with combined.open("w", encoding="utf-8", newline="\n") as f:
            f.write(f"資料抽出対象フォルダー: {meeting_dir.name}\n")
            for name, text in parts:
                f.write("\n" + "=" * 80 + "\n")
                f.write(f"資料ファイル: {name}\n")
                f.write("=" * 80 + "\n")
                f.write(text)
                f.write("\n")
        combined_name = str(combined.relative_to(meeting_dir))

    write_warning_report(meeting_dir, warnings)
    return ExtractionResult(extracted_files, combined_name, warnings, len(source_files))


def collect_user_text_files(meeting_dir: Path) -> list[Path]:
    return sorted([p for p in meeting_dir.iterdir() if is_user_text_source(p)], key=natural_key)
