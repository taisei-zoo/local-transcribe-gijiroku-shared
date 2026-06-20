# local_llm_postprocess_core.py
# -*- coding: utf-8 -*-
"""LM Studio後処理中核。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from prompts import GenType, build_prompt, normalize_gen_type_label, resolve_gen_type
from lmstudio_client import LMStudioClient


DEFAULT_MODEL_CATALOG = {
    "gpt-oss-20b": "openai/gpt-oss-20b",
    "gemma-4-e4b": "google/gemma-4-e4b",
    "gemma-4-12b": "google/gemma-4-12b",
    "gemma-4-26b": "google/gemma-4-26b-a4b",
    "gemma 3 12b": "google/gemma-3-12b",
}

DEFAULT_MAX_TOKENS_MAP = {
    GenType.POINT_SUMMARY_LONG.value: 90000,
    GenType.MINUTES.value: 90000,
    GenType.GENERAL_SUMMARY.value: 90000,
    GenType.SUMMARY_SHORT.value: 800,
    GenType.SUMMARY_MID.value: 1800,
    GenType.DECISIONS_TODOS.value: 2500,
    GenType.CORRECT_FULL.value: 90000,
}

DEFAULT_SUFFIX_MAP = {
    GenType.POINT_SUMMARY_LONG.value: ("要点要約（長）", ".txt"),
    GenType.MINUTES.value: ("議事録", ".txt"),
    GenType.GENERAL_SUMMARY.value: ("汎用要約", ".txt"),
    GenType.SUMMARY_SHORT.value: ("要約（短）", ".txt"),
    GenType.SUMMARY_MID.value: ("要約（中）", ".txt"),
    GenType.DECISIONS_TODOS.value: ("決定事項ToDo", ".md"),
    GenType.CORRECT_FULL.value: ("文字起こし_補正済全文", ".md"),
}


def normalize_gen_types(value: Any) -> list[str]:
    if value is None:
        return [GenType.POINT_SUMMARY_LONG.value]
    if isinstance(value, str):
        v = normalize_gen_type_label(value)
        return [v] if v else [GenType.POINT_SUMMARY_LONG.value]
    if isinstance(value, list):
        result = [normalize_gen_type_label(str(x)) for x in value if str(x).strip()]
        return result or [GenType.POINT_SUMMARY_LONG.value]
    return [GenType.POINT_SUMMARY_LONG.value]


def resolve_model_id(config: dict) -> tuple[str, str]:
    catalog = DEFAULT_MODEL_CATALOG.copy()
    user_catalog = config.get("lmstudio_model_catalog")
    if isinstance(user_catalog, dict):
        catalog.update({str(k): str(v) for k, v in user_catalog.items()})

    label = str(config.get("lmstudio_model_label", "gemma-4-12b")).strip() or "gemma-4-12b"
    explicit_id = str(config.get("lmstudio_model_id", "")).strip()
    if explicit_id:
        return label, explicit_id
    return label, catalog.get(label, label)


def gen_output_suffix(gen_type_label: str) -> tuple[str, str]:
    label = normalize_gen_type_label(gen_type_label)
    return DEFAULT_SUFFIX_MAP.get(label, (label, ".txt"))


def max_tokens_for(gen_type_label: str, config: dict) -> int:
    merged = DEFAULT_MAX_TOKENS_MAP.copy()
    user_map = config.get("lmstudio_max_tokens_map")
    if isinstance(user_map, dict):
        for k, v in user_map.items():
            try:
                merged[normalize_gen_type_label(str(k))] = int(v)
            except Exception:
                pass
    default_value = int(config.get("lmstudio_max_tokens_default", 90000))
    return int(merged.get(normalize_gen_type_label(gen_type_label), default_value))


def unique_path(path: Path) -> Path:
    if not path.exists():
        return path
    i = 2
    while True:
        candidate = path.with_name(f"{path.stem}_{i}{path.suffix}")
        if not candidate.exists():
            return candidate
        i += 1


def estimate_tokens_japanese(text: str) -> int:
    """PoC用のざっくり推定。日本語中心なので 1文字≒1トークン とみなす。"""
    return len(text or "")


def read_custom_instruction(meeting_dir: Path, config: dict) -> tuple[str | None, str | None]:
    filenames = config.get("custom_prompt_filenames") or ["AIへの指示.txt", "要約指示.txt"]
    if isinstance(filenames, str):
        filenames = [filenames]
    for name in filenames:
        path = meeting_dir / str(name)
        if path.exists() and path.is_file():
            text = path.read_text(encoding="utf-8-sig", errors="replace").strip()
            if text:
                return text, path.name
    return None, None


def save_used_instruction(meeting_dir: Path, instruction: str, config: dict) -> str | None:
    if not bool(config.get("save_used_prompt", True)):
        return None
    name = str(config.get("used_prompt_filename", "使用したAIへの指示.txt"))
    path = unique_path(meeting_dir / name)
    path.write_text(instruction, encoding="utf-8", newline="\n")
    return path.name


def lmstudio_postprocess(
    input_text: str,
    gen_type_label: str,
    meeting_title: str,
    meeting_dir: Path,
    config: dict,
    terms: list[str] | None = None,
) -> tuple[bool, str, str, dict]:
    gen_type = resolve_gen_type(gen_type_label)
    custom_instruction, custom_prompt_file = read_custom_instruction(meeting_dir, config)

    pack = build_prompt(
        gen_type,
        input_text,
        meeting_title=meeting_title,
        terms=terms or [],
        custom_instruction=custom_instruction,
    )

    base_url = str(config.get("lmstudio_base_url", "http://localhost:1234/v1")).strip()
    timeout_sec = float(config.get("lmstudio_timeout_sec", 7200.0))
    temperature = float(config.get("lmstudio_temperature", 0.2))
    max_tokens = max_tokens_for(gen_type.value, config)
    model_label, model_id = resolve_model_id(config)

    estimated_input_tokens = estimate_tokens_japanese(input_text)
    input_limit = int(config.get("llm_input_max_estimated_tokens", 150000))
    context_tokens = int(config.get("llm_context_tokens", 262144))
    prompt_buffer = int(config.get("llm_prompt_buffer_tokens", 22000))
    too_long_behavior = str(config.get("llm_too_long_behavior", "send_anyway"))
    warnings: list[str] = []

    if estimated_input_tokens > input_limit:
        msg = (
            f"推定入力トークン数が推奨上限を超えています。"
            f"推定={estimated_input_tokens} / 推奨上限={input_limit} / 挙動={too_long_behavior}"
        )
        warnings.append(msg)
        if too_long_behavior == "skip_postprocess":
            meta = {
                "gen_type": gen_type.value,
                "skipped": True,
                "reason": msg,
                "estimated_input_tokens": estimated_input_tokens,
                "input_limit": input_limit,
            }
            return True, "", "", meta
        if too_long_behavior == "fail_job":
            return False, "", msg, {
                "gen_type": gen_type.value,
                "estimated_input_tokens": estimated_input_tokens,
                "input_limit": input_limit,
            }

    if estimated_input_tokens + max_tokens + prompt_buffer > context_tokens:
        warnings.append(
            "推定上、入力+出力上限+プロンプト余白がコンテキスト長を超える可能性があります。"
            f" context={context_tokens}, input={estimated_input_tokens}, output={max_tokens}, buffer={prompt_buffer}"
        )

    used_prompt_file = save_used_instruction(meeting_dir, pack.used_instruction, config)

    meta = {
        "gen_type": gen_type.value,
        "model_label": model_label,
        "model_id": model_id,
        "base_url": base_url,
        "timeout_sec": timeout_sec,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "estimated_input_tokens": estimated_input_tokens,
        "llm_context_tokens": context_tokens,
        "llm_input_max_estimated_tokens": input_limit,
        "llm_prompt_buffer_tokens": prompt_buffer,
        "custom_prompt_file": custom_prompt_file,
        "used_prompt_file": used_prompt_file,
        "warnings": warnings,
    }

    client = LMStudioClient(
        base_url=base_url,
        api_key=str(config.get("lmstudio_api_key", "lm-studio")),
        timeout_sec=timeout_sec,
    )
    res = client.generate(
        model=model_id,
        system_prompt=pack.system,
        user_prompt=pack.user,
        temperature=temperature,
        max_tokens=max_tokens,
    )
    if not res.ok:
        return False, "", res.error, meta
    return True, res.text, "", meta


def write_lmstudio_outputs(
    input_text: str,
    meeting_dir: Path,
    output_base_stem: str,
    meeting_title: str,
    config: dict,
    terms: list[str] | None = None,
) -> list[dict]:
    outputs: list[dict] = []
    gen_types = normalize_gen_types(config.get("postprocess_gen_types"))

    for gen_type_label in gen_types:
        normalized_label = normalize_gen_type_label(gen_type_label)
        suffix, ext = gen_output_suffix(normalized_label)
        out_path = unique_path(meeting_dir / f"{output_base_stem}_{suffix}{ext}")

        ok, result_text, err, meta = lmstudio_postprocess(
            input_text=input_text,
            gen_type_label=normalized_label,
            meeting_title=meeting_title,
            meeting_dir=meeting_dir,
            config=config,
            terms=terms or [],
        )

        item = meta.copy()
        item["output_file"] = out_path.name
        item["ok"] = ok
        item["error"] = err

        if ok and not meta.get("skipped"):
            out_path.write_text(result_text, encoding="utf-8", newline="\n")
        elif ok and meta.get("skipped"):
            item["output_file"] = None
        else:
            err_path = unique_path(meeting_dir / f"{output_base_stem}_{suffix}_ERROR.txt")
            err_path.write_text(err, encoding="utf-8", newline="\n")
            item["error_file"] = err_path.name
        outputs.append(item)

    return outputs
