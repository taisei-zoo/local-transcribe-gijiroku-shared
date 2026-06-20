# shared_folder_queue_worker.py
# -*- coding: utf-8 -*-
"""
共有フォルダー運用版 親worker。

役割:
- 30分ごとにタスクスケジューラから起動される
- server.lock により二重起動を防止する
- 文字起こし依頼から _UPLOAD_DONE.txt がある会議フォルダーを古い順に処理する
- 処理中へmoveするのは常に現在処理する1会議フォルダーだけ
- ジョブ処理は meeting_job_runner.py を子プロセス起動して行う
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path


DEFAULT_CONFIG = {
    "base_dir": r"\\共有\文字起こし",
    "move_retry_count": 10,
    "move_retry_interval_sec": 3,
    "runner_script": "meeting_job_runner.py",
}

AUDIO_EXTENSIONS = {".wav", ".mp3", ".m4a", ".aac", ".flac", ".ogg", ".mp4", ".webm"}
DOCUMENT_EXTENSIONS = {".docx", ".xlsx", ".pdf", ".txt", ".md"}


@dataclass
class Paths:
    base_dir: Path
    request_dir: Path
    processing_dir: Path
    completed_dir: Path
    failed_dir: Path
    status_dir: Path
    lock_file: Path
    current_job_file: Path
    queue_status_file: Path
    log_file: Path


def now_str() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def ymd() -> str:
    return datetime.now().strftime("%Y%m%d")


def script_dir() -> Path:
    return Path(__file__).resolve().parent


def load_config() -> dict:
    config = DEFAULT_CONFIG.copy()
    path = script_dir() / "config.json"
    if path.exists():
        config.update(json.loads(path.read_text(encoding="utf-8-sig")))
    return config


def build_paths(config: dict) -> Paths:
    base = Path(config["base_dir"])
    status = base / "_status"
    return Paths(
        base_dir=base,
        request_dir=base / "文字起こし依頼",
        processing_dir=base / "文字起こし処理中",
        completed_dir=base / "文字起こし完了",
        failed_dir=base / "文字起こし失敗",
        status_dir=status,
        lock_file=status / "server.lock",
        current_job_file=status / "現在処理中.txt",
        queue_status_file=status / "キュー状況.txt",
        log_file=status / "処理ログ.txt",
    )


def ensure_directories(paths: Paths) -> None:
    for p in [paths.base_dir, paths.request_dir, paths.processing_dir, paths.completed_dir, paths.failed_dir, paths.status_dir]:
        p.mkdir(parents=True, exist_ok=True)


def log(paths: Paths, message: str, level: str = "INFO") -> None:
    line = f"[{now_str()}] [{level}] {message}\n"
    print(line, end="", flush=True)
    try:
        with paths.log_file.open("a", encoding="utf-8", newline="\n") as f:
            f.write(line)
    except Exception:
        pass


def upload_done_time(folder: Path) -> float:
    done = folder / "_UPLOAD_DONE.txt"
    try:
        return done.stat().st_ctime
    except Exception:
        return done.stat().st_mtime


def find_ready_jobs(request_dir: Path) -> list[Path]:
    if not request_dir.exists():
        return []
    jobs = [p for p in request_dir.iterdir() if p.is_dir() and (p / "_UPLOAD_DONE.txt").exists()]
    jobs.sort(key=upload_done_time)
    return jobs


def count_files(folder: Path, exts: set[str]) -> int:
    try:
        return sum(1 for p in folder.iterdir() if p.is_file() and p.suffix.lower() in exts)
    except Exception:
        return 0


def list_today_dirs(parent: Path) -> list[str]:
    d = parent / ymd()
    if not d.exists():
        return []
    return sorted([p.name for p in d.iterdir() if p.is_dir()])


def read_lock_summary(paths: Paths) -> str:
    if not paths.lock_file.exists():
        return "server.lockなし"
    try:
        return paths.lock_file.read_text(encoding="utf-8", errors="replace").strip()
    except Exception:
        return "server.lockあり（読み取り不可）"


def write_current_job_none(paths: Paths) -> None:
    paths.current_job_file.write_text(f"現在の状態: 処理中なし\n最終更新: {now_str()}\n", encoding="utf-8")


def write_current_job(paths: Paths, job_dir: Path, status: str) -> None:
    text = f"現在の状態: {status}\n会議名: {job_dir.name}\n開始/更新時刻: {now_str()}\nフォルダー: {job_dir}\n"
    paths.current_job_file.write_text(text, encoding="utf-8")


def write_queue_status(paths: Paths) -> None:
    jobs = find_ready_jobs(paths.request_dir)
    processing = [p.name for p in paths.processing_dir.iterdir() if p.is_dir()] if paths.processing_dir.exists() else []
    lines: list[str] = []
    lines.append(f"最終更新: {now_str()}")
    lines.append("")
    lines.append("【lock状態】")
    lines.append(read_lock_summary(paths))
    lines.append("")
    lines.append("【処理中】")
    lines.extend(processing if processing else ["なし"])
    lines.append("")
    lines.append("【次回処理候補】")
    if jobs:
        first = jobs[0]
        t = datetime.fromtimestamp(upload_done_time(first)).strftime("%Y-%m-%d %H:%M:%S")
        lines.append(f"{first.name} / 登録完了: {t} / 音声: {count_files(first, AUDIO_EXTENSIONS)}件 / 資料等: {count_files(first, DOCUMENT_EXTENSIONS)}件")
    else:
        lines.append("なし")
    lines.append("")
    lines.append("【処理待ち一覧】")
    if jobs:
        for idx, job in enumerate(jobs, start=1):
            t = datetime.fromtimestamp(upload_done_time(job)).strftime("%Y-%m-%d %H:%M:%S")
            lines.append(f"{idx}. {job.name} 登録完了: {t} 音声: {count_files(job, AUDIO_EXTENSIONS)}件 資料等: {count_files(job, DOCUMENT_EXTENSIONS)}件")
    else:
        lines.append("なし")
    lines.append("")
    lines.append("【完了 本日分】")
    lines.extend(list_today_dirs(paths.completed_dir) or ["なし"])
    lines.append("")
    lines.append("【失敗 本日分】")
    lines.extend(list_today_dirs(paths.failed_dir) or ["なし"])
    lines.append("")
    paths.queue_status_file.write_text("\n".join(lines), encoding="utf-8")


def acquire_lock(paths: Paths) -> bool:
    try:
        fd = os.open(str(paths.lock_file), os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        return False
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
        f.write(f"開始日時: {now_str()}\n")
        f.write(f"サーバー名: {socket.gethostname()}\n")
        f.write(f"プロセスID: {os.getpid()}\n")
    return True


def release_lock(paths: Paths) -> None:
    try:
        if paths.lock_file.exists():
            paths.lock_file.unlink()
    except Exception:
        pass


def unique_dir(path: Path) -> Path:
    if not path.exists():
        return path
    i = 2
    while True:
        candidate = path.parent / f"{path.name}_{i}"
        if not candidate.exists():
            return candidate
        i += 1


def move_dir_with_retry(src: Path, dst_parent: Path, retry_count: int, retry_interval_sec: int) -> Path:
    dst_parent.mkdir(parents=True, exist_ok=True)
    dst = unique_dir(dst_parent / src.name)
    last_err: Exception | None = None
    for i in range(1, retry_count + 1):
        try:
            shutil.move(str(src), str(dst))
            return dst
        except Exception as e:
            last_err = e
            if i < retry_count:
                time.sleep(retry_interval_sec)
    raise RuntimeError(f"フォルダー移動に失敗しました: {src} -> {dst} / {last_err}") from last_err


def move_to_dated_dir(src: Path, parent: Path, retry_count: int, retry_interval_sec: int) -> Path:
    return move_dir_with_retry(src, parent / ymd(), retry_count, retry_interval_sec)


def run_runner(config: dict, meeting_dir: Path, paths: Paths) -> int:
    runner_script = Path(str(config.get("runner_script", "meeting_job_runner.py")))
    if not runner_script.is_absolute():
        runner_script = script_dir() / runner_script
    config_path = script_dir() / "config.json"
    cmd = [sys.executable, str(runner_script), str(meeting_dir), "--config", str(config_path)]
    log(paths, "RUNNER START: " + " ".join(cmd))
    result = subprocess.run(cmd, cwd=str(script_dir()))
    log(paths, f"RUNNER END: returncode={result.returncode}")
    return int(result.returncode)


def find_process_result_json(meeting_dir: Path, config: dict) -> Path | None:
    """
    処理結果.json を探す。
    成功時整理後は「作成に使用したファイル」配下に移動されるため、両方を見る。
    """
    candidates = [
        meeting_dir / "処理結果.json",
    ]

    detail_folder_name = str(config.get("detail_folder_name", "作成に使用したファイル")).strip() or "作成に使用したファイル"
    candidates.append(meeting_dir / detail_folder_name / "処理結果.json")

    for p in candidates:
        if p.exists():
            return p

    return None


def job_result_says_success(meeting_dir: Path, config: dict) -> bool:
    """
    子プロセスのreturncodeが異常でも、
    処理結果.json が success なら成功扱いにする。
    """
    result_path = find_process_result_json(meeting_dir, config)
    if result_path is None:
        return False

    try:
        data = json.loads(result_path.read_text(encoding="utf-8-sig"))
        return str(data.get("status", "")).lower() == "success"
    except Exception:
        return False


def main() -> int:
    config = load_config()
    paths = build_paths(config)
    ensure_directories(paths)
    write_queue_status(paths)

    if not acquire_lock(paths):
        log(paths, "server.lock exists. another worker may be running. queue status updated only.")
        write_queue_status(paths)
        return 0

    retry_count = int(config.get("move_retry_count", 10))
    retry_interval = int(config.get("move_retry_interval_sec", 3))

    try:
        log(paths, "START")
        while True:
            write_queue_status(paths)
            jobs = find_ready_jobs(paths.request_dir)
            if not jobs:
                write_current_job_none(paths)
                log(paths, "QUEUE EMPTY")
                break

            job = jobs[0]
            processing_job: Path | None = None
            try:
                log(paths, f"CLAIM JOB: {job.name}")
                processing_job = move_dir_with_retry(job, paths.processing_dir, retry_count, retry_interval)
                write_current_job(paths, processing_job, "処理中")
                write_queue_status(paths)

                code = run_runner(config, processing_job, paths)

                if code == 0:
                    moved = move_to_dated_dir(processing_job, paths.completed_dir, retry_count, retry_interval)
                    log(paths, f"SUCCESS MOVE: {moved}")

                elif job_result_says_success(processing_job, config):
                    log(
                        paths,
                        f"RUNNER returncode={code} だが、処理結果.json は success のため成功扱いにします: {processing_job.name}",
                        level="WARNING",
                    )
                    moved = move_to_dated_dir(processing_job, paths.completed_dir, retry_count, retry_interval)
                    log(paths, f"SUCCESS MOVE WITH WARNING: {moved}")

                else:
                    moved = move_to_dated_dir(processing_job, paths.failed_dir, retry_count, retry_interval)
                    log(paths, f"FAILED MOVE: {moved}", level="ERROR")
            except Exception as e:
                log(paths, f"JOB ERROR: {e}", level="ERROR")
                if processing_job is not None and processing_job.exists():
                    try:
                        moved = move_to_dated_dir(processing_job, paths.failed_dir, retry_count, retry_interval)
                        log(paths, f"FAILED MOVE AFTER EXCEPTION: {moved}", level="ERROR")
                    except Exception as e2:
                        log(paths, f"FAILED MOVE ERROR: {e2}", level="ERROR")
            finally:
                write_current_job_none(paths)
                write_queue_status(paths)
        log(paths, "END")
        return 0
    finally:
        write_current_job_none(paths)
        release_lock(paths)
        try:
            write_queue_status(paths)
        except Exception:
            pass


if __name__ == "__main__":
    raise SystemExit(main())
