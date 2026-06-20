# meeting_job_runner.py
# -*- coding: utf-8 -*-
"""
1会議フォルダー単位のジョブ実行担当。

対応:
- 音声 → Whisper文字起こし
- txt/md → そのまま要約材料へ
- docx/xlsx/pdf → Pythonライブラリでテキスト抽出し要約材料へ
- LM Studioで「要点要約（長）」「議事録」「汎用要約（自由指示）」を生成
"""

from __future__ import annotations

import argparse
import gc
import json
import re
import sys
import traceback
from datetime import datetime
from pathlib import Path

from whisper_transcribe_core import (
    add_nvidia_bins_to_path,
    build_initial_prompt,
    get_model,
    load_terms_file,
    safe_filename,
    transcribe_one_file_to_outputs,
    unique_path,
)
from document_text_extract_core import collect_user_text_files, extract_documents_to_folder, read_text_lossy
from local_llm_postprocess_core import write_lmstudio_outputs


AUDIO_EXTENSIONS = {".wav", ".mp3", ".m4a", ".aac", ".flac", ".ogg", ".mp4", ".webm"}

DEFAULT_CONFIG = {
    "model_name": "large-v3",
    "device_mode": "auto",
    "language": "ja",
    "beam_size": 5,
    "write_segments_csv": True,
    "enable_lmstudio_postprocess": True,
    "postprocess_gen_types": ["要点要約（長）"],
    "postprocess_failure_fails_job": True,
    "enable_document_text_extract": True,
    "lmstudio_base_url": "http://localhost:1234/v1",
    "lmstudio_model_label": "gemma-4-12b",
    "lmstudio_timeout_sec": 7200.0,
}


def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def natural_key(path: Path):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", path.name)]


def load_config(config_path: Path | None) -> dict:
    config = DEFAULT_CONFIG.copy()
    if config_path is not None and config_path.exists():
        user_config = json.loads(config_path.read_text(encoding="utf-8-sig"))
        config.update(user_config)
    return config


def normalize_gen_type(raw: str) -> str | None:
    """
    依頼情報.json の生成タイプ名を、サーバー側で使う正式名に寄せる。
    """
    value = str(raw or "").strip()
    if not value:
        return None

    aliases = {
        "要約（長）": "要点要約（長）",
        "要点要約": "要点要約（長）",
        "要点要約（長）": "要点要約（長）",
        "議事録": "議事録",
        "議事録（整形）": "議事録",
        "汎用要約": "汎用要約（自由指示）",
        "汎用要約（自由指示）": "汎用要約（自由指示）",
    }

    return aliases.get(value, value)


def load_request_info(meeting_dir: Path) -> tuple[dict, str | None]:
    """
    職員側GUIが作成した依頼情報.jsonを読む。
    旧名 request_info.json も一応見る。
    """
    for name in ["依頼情報.json", "request_info.json"]:
        p = meeting_dir / name
        if p.exists():
            try:
                return json.loads(p.read_text(encoding="utf-8-sig")), name
            except Exception:
                return {}, name
    return {}, None


def get_requested_gen_type(request_info: dict) -> str | None:
    """
    依頼情報.json から生成タイプを取り出す。
    GUI側のキー名揺れに備えて複数見る。
    """
    for key in ["生成タイプ", "gen_type", "generation_type", "postprocess_gen_type"]:
        if key in request_info:
            return normalize_gen_type(str(request_info.get(key, "")))
    return None


def apply_request_info_to_config(meeting_dir: Path, config: dict) -> tuple[dict, dict, str | None, str | None]:
    """
    依頼情報.json の内容を、このジョブ実行中だけ config に反映する。
    GUIで「議事録」を選んだ場合、出力ファイル名も処理結果.jsonも議事録になる。
    """
    job_config = config.copy()
    request_info, request_info_file = load_request_info(meeting_dir)
    requested_gen_type = get_requested_gen_type(request_info)

    if requested_gen_type:
        job_config["postprocess_gen_types"] = [requested_gen_type]

    return job_config, request_info, request_info_file, requested_gen_type


def find_audio_files(meeting_dir: Path) -> list[Path]:
    return sorted([p for p in meeting_dir.iterdir() if p.is_file() and p.suffix.lower() in AUDIO_EXTENSIONS], key=natural_key)


def write_error_file(meeting_dir: Path, error_text: str) -> None:
    (meeting_dir / "_error.txt").write_text(error_text, encoding="utf-8")


def write_json(path: Path, data: dict) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def append_header(f, label: str, name: str) -> None:
    f.write("\n")
    f.write("=" * 80 + "\n")
    f.write(f"{label}: {name}\n")
    f.write("=" * 80 + "\n")


def move_or_rename_unique(src: Path, dst: Path) -> str | None:
    """
    src を dst に移動またはリネームする。
    同名があれば _2, _3... を付ける。
    戻り値は移動後のファイル名。失敗時は None。
    """
    try:
        if not src.exists():
            return None

        dst.parent.mkdir(parents=True, exist_ok=True)
        dst = unique_path(dst)
        src.replace(dst)
        return dst.name
    except Exception:
        return None


def rename_user_outputs_after_success(meeting_dir: Path, result: dict) -> None:
    """
    成功後、完了フォルダー直下に残す成果物だけをユーザー向け名称にする。
    システム内部処理中は _all_ のまま扱い、最後だけ見やすくする。
    """
    rename_map = {
        "_all_文字起こし結果.txt": "文字起こし結果（全体）.txt",
        "_all_要点要約（長）.txt": "要点要約（長）.txt",
        "_all_議事録.txt": "議事録.txt",
        "_all_議事録.txt": "議事録.txt",
        "_all_汎用要約.txt": "汎用要約.txt",
        "_all_汎用要約（自由指示）.txt": "汎用要約（自由指示）.txt",
    }

    renamed: dict[str, str] = {}

    for old_name, new_name in rename_map.items():
        old_path = meeting_dir / old_name
        if old_path.exists():
            moved_name = move_or_rename_unique(old_path, meeting_dir / new_name)
            if moved_name:
                renamed[old_name] = moved_name

    if renamed:
        result["renamed_user_outputs"] = renamed


def organize_success_outputs(meeting_dir: Path, config: dict, result: dict) -> None:
    """
    成功時、ユーザーが普段見なくてよい内部ファイルを
    「作成に使用したファイル」フォルダーへ退避する。
    """
    if not bool(config.get("organize_success_outputs", True)):
        return

    detail_folder_name = str(config.get("detail_folder_name", "作成に使用したファイル")).strip() or "作成に使用したファイル"
    detail_dir = meeting_dir / detail_folder_name
    detail_dir.mkdir(exist_ok=True)

    moved: list[str] = []

    # フォルダー単位で退避。退避後はユーザー向け名称にする。
    folder_moves = {
        "_抽出テキスト": "抽出テキスト",
    }

    for old_name, new_name in folder_moves.items():
        old_path = meeting_dir / old_name
        moved_name = move_or_rename_unique(old_path, detail_dir / new_name)
        if moved_name:
            moved.append(moved_name)

    # ファイル単位で退避。退避後はユーザー向け名称にするものだけ変更。
    file_moves = {
        "_all_要約入力.txt": "要約入力テキスト.txt",
        "_all_入力テキスト結合.txt": "入力テキスト結合.txt",
        "_UPLOAD_DONE.txt": "_UPLOAD_DONE.txt",
        "AIへの指示.txt": "AIへの指示.txt",
        "要約指示.txt": "要約指示.txt",
        "使用したAIへの指示.txt": "使用したAIへの指示.txt",
        "依頼情報.json": "依頼情報.json",
        "request_info.json": "request_info.json",
        "文字抽出できなかったファイル.json": "文字抽出できなかったファイル.json",
    }

    for old_name, new_name in file_moves.items():
        old_path = meeting_dir / old_name
        moved_name = move_or_rename_unique(old_path, detail_dir / new_name)
        if moved_name:
            moved.append(moved_name)

    # セグメントCSVは詳細確認用なので退避
    for p in list(meeting_dir.glob("*_segments.csv")):
        moved_name = move_or_rename_unique(p, detail_dir / p.name)
        if moved_name:
            moved.append(moved_name)

    result["organized_detail_folder"] = detail_folder_name
    result["organized_moved_items"] = moved


def run_audio_transcription(meeting_dir: Path, audio_files: list[Path], terms: list[str], config: dict, result: dict) -> Path | None:
    if not audio_files:
        return None

    initial_prompt = build_initial_prompt(terms)
    # whisper_model_path が指定されていればローカルモデルフォルダーを優先する。
    model_name = str(config.get("whisper_model_path") or config.get("model_name", "large-v3"))
    device_mode = str(config.get("device_mode", "auto"))
    whisper_download_root = str(config.get("whisper_download_root", "")).strip() or None
    whisper_local_files_only = bool(config.get("whisper_local_files_only", False))
    language = str(config.get("language", "ja"))
    beam_size = int(config.get("beam_size", 5))
    write_segments_csv = bool(config.get("write_segments_csv", True))

    print(f"[INFO] transcription start: folder={meeting_dir.name} audio_count={len(audio_files)} model={model_name} device_mode={device_mode}", flush=True)
    model = get_model(
        model_name,
        device_pref=device_mode,
        download_root=whisper_download_root,
        local_files_only=whisper_local_files_only,
    )
    all_path = unique_path(meeting_dir / "_all_文字起こし結果.txt")

    with all_path.open("w", encoding="utf-8", newline="\n") as f_all:
        f_all.write(f"会議フォルダー: {meeting_dir.name}\n")
        f_all.write(f"開始日時: {result['started_at']}\n")
        f_all.write(f"Whisperモデル: {model_name}\n")
        f_all.write(f"実行モード: {device_mode}\n")
        f_all.write(f"音声ファイル数: {len(audio_files)}\n")
        for idx, audio_path in enumerate(audio_files, start=1):
            print(f"[INFO] transcribe [{idx}/{len(audio_files)}]: {audio_path.name}", flush=True)
            base = safe_filename(audio_path.stem)
            txt_out = unique_path(meeting_dir / f"{base}_文字起こし結果.txt")
            csv_out = unique_path(meeting_dir / f"{base}_segments.csv") if write_segments_csv else None
            meta = transcribe_one_file_to_outputs(
                model=model,
                audio_path=audio_path,
                txt_out=txt_out,
                csv_out=csv_out,
                initial_prompt=initial_prompt,
                language=language,
                beam_size=beam_size,
            )
            append_header(f_all, "音声ファイル", audio_path.name)
            f_all.write(txt_out.read_text(encoding="utf-8", errors="replace"))
            f_all.write("\n")
            f_all.flush()
            result["audio_files"].append(meta)
            gc.collect()

    try:
        del model
    except Exception:
        pass
    gc.collect()
    return all_path


def combine_inputs_for_llm(meeting_dir: Path, audio_all_path: Path | None, text_files: list[Path], extracted_combined: Path | None, result: dict) -> Path:
    out_path = unique_path(meeting_dir / "_all_要約入力.txt")
    with out_path.open("w", encoding="utf-8", newline="\n") as f:
        f.write(f"対象フォルダー: {meeting_dir.name}\n")
        f.write(f"作成日時: {now_str()}\n")
        if audio_all_path and audio_all_path.exists():
            append_header(f, "文字起こし結果", audio_all_path.name)
            f.write(audio_all_path.read_text(encoding="utf-8", errors="replace"))
            f.write("\n")
        for txt in text_files:
            append_header(f, "入力テキスト", txt.name)
            f.write(read_text_lossy(txt))
            f.write("\n")
        if extracted_combined and extracted_combined.exists():
            append_header(f, "資料抽出テキスト", extracted_combined.name)
            f.write(extracted_combined.read_text(encoding="utf-8", errors="replace"))
            f.write("\n")
    result["llm_input_file"] = out_path.name
    return out_path


def run_lm_postprocess_if_enabled(meeting_dir: Path, input_path: Path, terms: list[str], config: dict, result: dict) -> None:
    if not bool(config.get("enable_lmstudio_postprocess", True)):
        result["postprocess"] = {"enabled": False}
        return

    input_text = input_path.read_text(encoding="utf-8", errors="replace").strip()
    if not input_text:
        raise RuntimeError(f"後処理対象テキストが空です: {input_path.name}")

    meeting_title = str(config.get("meeting_title", "")).strip() or meeting_dir.name
    outputs = write_lmstudio_outputs(
        input_text=input_text,
        meeting_dir=meeting_dir,
        output_base_stem="_all",
        meeting_title=meeting_title,
        config=config,
        terms=terms,
    )
    result["postprocess"] = {"enabled": True, "input_file": input_path.name, "outputs": outputs}

    failed = [x for x in outputs if not x.get("ok")]
    if failed and bool(config.get("postprocess_failure_fails_job", True)):
        raise RuntimeError(f"LM Studio後処理に失敗しました: {failed[0].get('error')}")


def run_job(meeting_dir: Path, config: dict) -> int:
    if not meeting_dir.exists() or not meeting_dir.is_dir():
        raise FileNotFoundError(f"会議フォルダーが存在しません: {meeting_dir}")

    # 依頼情報.json の「生成タイプ」を、このジョブ用configに反映する。
    # これをしないと、AIへの指示.txt は議事録でも、
    # 出力ファイル名・処理結果.json は config.json の標準値「要点要約（長）」になる。
    config, request_info, request_info_file, requested_gen_type = apply_request_info_to_config(meeting_dir, config)

    added = add_nvidia_bins_to_path()
    print(f"[INFO] NVIDIA DLL PATH add: {len(added)} dirs", flush=True)

    audio_files = find_audio_files(meeting_dir)
    text_files = collect_user_text_files(meeting_dir)
    terms = load_terms_file(meeting_dir / "固有名詞.txt")

    started_at = now_str()
    process_result_path = meeting_dir / "処理結果.json"
    result = {
        "status": "running",
        "meeting_folder": meeting_dir.name,
        "started_at": started_at,
        "finished_at": None,
        "model_name": str(config.get("model_name", "large-v3")),
        "device_mode": str(config.get("device_mode", "auto")),
        "language": str(config.get("language", "ja")),
        "beam_size": int(config.get("beam_size", 5)),
        "audio_count": len(audio_files),
        "text_count": len(text_files),
        "terms_count": len(terms),
        "request_info_file": request_info_file,
        "requested_gen_type": requested_gen_type,
        "postprocess_gen_types": list(config.get("postprocess_gen_types", [])),
        "audio_files": [],
        "document_extract": None,
    }
    write_json(process_result_path, result)

    try:
        print(f"[INFO] job start: folder={meeting_dir.name} audio={len(audio_files)} text={len(text_files)}", flush=True)

        audio_all_path = run_audio_transcription(meeting_dir, audio_files, terms, config, result) if audio_files else None
        if audio_all_path:
            result["all_transcript_file"] = audio_all_path.name
            write_json(process_result_path, result)

        extracted_combined: Path | None = None
        if bool(config.get("enable_document_text_extract", True)):
            ex_result = extract_documents_to_folder(meeting_dir, config)
            result["document_extract"] = {
                "source_count": ex_result.source_count,
                "extracted_text_files": ex_result.extracted_text_files,
                "combined_text_file": ex_result.combined_text_file,
                "warnings_count": len(ex_result.warnings),
            }
            if ex_result.combined_text_file:
                extracted_combined = meeting_dir / ex_result.combined_text_file
            write_json(process_result_path, result)

        if not audio_all_path and not text_files and not extracted_combined:
            raise RuntimeError("音声、txt/md、Word/Excel/PDFのいずれも処理対象が見つかりません。")

        llm_input_path = combine_inputs_for_llm(meeting_dir, audio_all_path, text_files, extracted_combined, result)
        write_json(process_result_path, result)

        run_lm_postprocess_if_enabled(meeting_dir, llm_input_path, terms, config, result)

        result["status"] = "success"
        result["finished_at"] = now_str()

        # 成功後、まずユーザー向け成果物の名前を整える
        rename_user_outputs_after_success(meeting_dir, result)

        if bool(config.get("organize_success_outputs", True)):
            # 内部ファイルを「作成に使用したファイル」へ退避する
            organize_success_outputs(meeting_dir, config, result)

            # 整理結果も含めて処理結果.jsonを書き込む
            write_json(process_result_path, result)

            # 処理結果.json 自体も詳細フォルダーへ移動する
            detail_folder_name = str(config.get("detail_folder_name", "作成に使用したファイル")).strip() or "作成に使用したファイル"
            detail_dir = meeting_dir / detail_folder_name
            move_or_rename_unique(process_result_path, detail_dir / "処理結果.json")
        else:
            # 整理しない場合は直下に処理結果.jsonを残す
            write_json(process_result_path, result)

        print(f"[INFO] job success: {meeting_dir.name}", flush=True)
        return 0

    except Exception as e:
        result["status"] = "failed"
        result["finished_at"] = now_str()
        result["error"] = str(e)
        write_json(process_result_path, result)
        error_text = f"失敗日時: {now_str()}\n会議フォルダー: {meeting_dir.name}\nエラー内容:\n{traceback.format_exc()}\n"
        write_error_file(meeting_dir, error_text)
        print(f"[ERROR] job failed: {meeting_dir.name} err={e}", flush=True)
        return 1


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("meeting_dir", help="処理対象の会議フォルダー")
    parser.add_argument("--config", default=None, help="config.json のパス")
    args = parser.parse_args()
    meeting_dir = Path(args.meeting_dir)
    config_path = Path(args.config) if args.config else None
    try:
        config = load_config(config_path)
        return run_job(meeting_dir, config)
    except Exception:
        error_text = f"失敗日時: {now_str()}\n会議フォルダー: {meeting_dir}\nエラー内容:\n{traceback.format_exc()}\n"
        try:
            if meeting_dir.exists():
                write_error_file(meeting_dir, error_text)
        except Exception:
            pass
        print(error_text, file=sys.stderr, flush=True)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
