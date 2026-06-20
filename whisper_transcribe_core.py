# whisper_transcribe_core.py
# -*- coding: utf-8 -*-
"""
共有フォルダー運用版 ローカル文字起こしツール - Whisper中核処理

役割:
- NVIDIA系DLLパス追加
- faster-whisperのモデル読み込み
- GPU / CPU / auto 切替
- 固有名詞.txt を Whisper initial_prompt に渡す
- 1音声ファイル単位で文字起こし結果txt/csvを逐次保存
"""

from __future__ import annotations

import csv
import os
import site
import time
from pathlib import Path
from typing import Iterable

from faster_whisper import WhisperModel


MODEL_CACHE: dict[str, WhisperModel] = {}


def add_nvidia_bins_to_path() -> list[str]:
    """pipで入ったNVIDIA系DLLのbinフォルダーをPATHへ追加する。"""
    candidates: list[str] = []
    try:
        candidates += site.getsitepackages()
    except Exception:
        pass
    try:
        candidates.append(site.getusersitepackages())
    except Exception:
        pass

    subdirs = [
        ("nvidia", "cublas", "bin"),
        ("nvidia", "cudnn", "bin"),
        ("nvidia", "cuda_runtime", "bin"),
        ("nvidia", "cuda_nvrtc", "bin"),
        ("nvidia", "curand", "bin"),
        ("nvidia", "cufft", "bin"),
    ]

    added: list[str] = []
    for sp in candidates:
        if not sp:
            continue
        for parts in subdirs:
            p = os.path.join(sp, *parts)
            if os.path.isdir(p) and p not in added:
                os.environ["PATH"] = p + os.pathsep + os.environ.get("PATH", "")
                added.append(p)
    return added


def safe_filename(stem: str) -> str:
    """Windowsで安全なファイル名に整形する。"""
    for ch in ['\\', '/', ':', '*', '?', '"', '<', '>', '|']:
        stem = stem.replace(ch, '_')
    stem = stem.strip()
    return stem if stem else "transcript"


def unique_path(path: Path) -> Path:
    """同名ファイルがある場合、_2, _3... を付けて衝突回避する。"""
    if not path.exists():
        return path
    i = 2
    while True:
        candidate = path.with_name(f"{path.stem}_{i}{path.suffix}")
        if not candidate.exists():
            return candidate
        i += 1


def get_model(model_size: str, device_pref: str = "auto", download_root: str | None = None, local_files_only: bool = False) -> WhisperModel:
    """
    指定モデルサイズの WhisperModel をキャッシュ付きで取得する。

    device_pref:
      - auto: GPU試行 → 失敗時CPUフォールバック
      - gpu : GPU固定。失敗時は例外
      - cpu : CPU固定
    """
    model_size = (model_size or "large-v3").strip()
    device_pref = (device_pref or "auto").strip().lower()
    download_root = (download_root or "").strip() or None

    def _cache_key(ms: str, dev: str, ct: str) -> str:
        return f"{ms}|{dev}|{ct}|{download_root or ''}|local_only={bool(local_files_only)}"

    if device_pref == "cpu":
        candidates = [("cpu", "int8")]
    elif device_pref == "gpu":
        candidates = [("cuda", "float16")]
    else:
        candidates = [("cuda", "float16"), ("cpu", "int8")]

    last_err: Exception | None = None
    for device, compute_type in candidates:
        key = _cache_key(model_size, device, compute_type)
        if key in MODEL_CACHE:
            return MODEL_CACHE[key]
        try:
            print(
                f"[INFO] Whisperモデル読み込み開始: model={model_size} "
                f"device={device} compute_type={compute_type} pref={device_pref}",
                flush=True,
            )
            kwargs = {}
            if download_root:
                kwargs["download_root"] = download_root
            if local_files_only:
                kwargs["local_files_only"] = True
            try:
                model = WhisperModel(model_size, device=device, compute_type=compute_type, **kwargs)
            except TypeError:
                # faster-whisperのバージョン差異に備え、追加引数が未対応なら通常呼び出しに戻す。
                model = WhisperModel(model_size, device=device, compute_type=compute_type)
            try:
                setattr(model, "_loaded_device", device)
                setattr(model, "_loaded_compute_type", compute_type)
                setattr(model, "_device_pref", device_pref)
            except Exception:
                pass
            MODEL_CACHE[key] = model
            print(
                f"[INFO] Whisperモデル読み込み完了: model={model_size} "
                f"device={device} compute_type={compute_type}",
                flush=True,
            )
            return model
        except Exception as e:
            last_err = e
            print(
                f"[WARN] Whisperモデル読み込み失敗: model={model_size} "
                f"device={device} compute_type={compute_type} err={e}",
                flush=True,
            )
            if device_pref == "gpu":
                raise RuntimeError(
                    "GPU固定が選択されていますが、CUDAでWhisperモデルを読み込めませんでした。"
                    f" model={model_size} err={e}"
                ) from e

    raise RuntimeError(
        f"Whisperモデルのロードに失敗しました。model={model_size} pref={device_pref} last_error={last_err}"
    ) from last_err


def load_terms_file(terms_path: Path) -> list[str]:
    """固有名詞.txt を読み込む。空行は除外。"""
    if not terms_path.exists():
        return []
    text = terms_path.read_text(encoding="utf-8-sig", errors="replace")
    return [line.strip() for line in text.splitlines() if line.strip()]


def build_initial_prompt(terms: Iterable[str]) -> str | None:
    """固有名詞一覧から Whisper initial_prompt を作成する。"""
    items = [t.strip() for t in terms if t and t.strip()]
    if not items:
        return None
    return "用語: " + "、".join(items)


def transcribe_one_file_to_outputs(
    model: WhisperModel,
    audio_path: Path,
    txt_out: Path,
    csv_out: Path | None = None,
    initial_prompt: str | None = None,
    language: str = "ja",
    beam_size: int = 5,
) -> dict:
    """
    1音声ファイルを文字起こしし、結果をファイルへ保存する。

    メモリ対策:
    - segmentsをlist化しない
    - セグメントを受け取り次第、txt/csvへ逐次書き込み
    """
    t0 = time.perf_counter()

    segments, info = model.transcribe(
        str(audio_path),
        language=language,
        beam_size=beam_size,
        initial_prompt=initial_prompt,
    )

    txt_out.parent.mkdir(parents=True, exist_ok=True)
    if csv_out is not None:
        csv_out.parent.mkdir(parents=True, exist_ok=True)

    segment_count = 0
    with txt_out.open("w", encoding="utf-8", newline="\n") as f_txt:
        if csv_out is not None:
            with csv_out.open("w", encoding="utf-8-sig", newline="") as f_csv:
                writer = csv.writer(f_csv)
                writer.writerow(["start", "end", "text"])
                for seg in segments:
                    segment_count += 1
                    line = f"[{seg.start:.1f} - {seg.end:.1f}] {seg.text}"
                    f_txt.write(line + "\n")
                    writer.writerow([f"{seg.start:.3f}", f"{seg.end:.3f}", seg.text])
        else:
            for seg in segments:
                segment_count += 1
                line = f"[{seg.start:.1f} - {seg.end:.1f}] {seg.text}"
                f_txt.write(line + "\n")

    elapsed = time.perf_counter() - t0
    return {
        "audio_file": audio_path.name,
        "output_txt": txt_out.name,
        "output_csv": csv_out.name if csv_out is not None else None,
        "elapsed_sec": elapsed,
        "duration_sec": getattr(info, "duration", None),
        "language": getattr(info, "language", None),
        "language_probability": getattr(info, "language_probability", None),
        "segment_count": segment_count,
        "model_device": getattr(model, "_loaded_device", None),
        "model_compute_type": getattr(model, "_loaded_compute_type", None),
        "device_pref": getattr(model, "_device_pref", None),
    }
