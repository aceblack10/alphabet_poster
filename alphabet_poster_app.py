#!/usr/bin/env python3
from __future__ import annotations

import base64
import copy
import hashlib
import json
import os
import re
import string
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Dict, Iterator, Tuple
from urllib.parse import urlencode

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
import requests
import streamlit as st

from alphabet_poster_generator import STYLE_PRESETS, build_prompt, generate_image
from dotenv import load_dotenv

load_dotenv()


COMFYUI_DEFAULT_API_BASE = "http://192.168.50.3:8188"
COMFYUI_PROMPT_PLACEHOLDER = "{{PROMPT}}"
COMFYUI_WORKFLOW_DIR = Path(__file__).with_name("comfyui_workflows")
COMFYUI_WORKFLOW_PRESETS = {
    "FLUX 2 Klein 4B FP8 (recommended)": COMFYUI_WORKFLOW_DIR / "alphabet_poster_flux2_klein_api.json",
    "FLUX 2 Dev FP8 (native safetensors)": COMFYUI_WORKFLOW_DIR / "alphabet_poster_flux2_dev_fp8_api.json",
    "FLUX 2 Dev Q4 GGUF": COMFYUI_WORKFLOW_DIR / "alphabet_poster_flux2_gguf_api.json",
    "FLUX 2 Turbo (experimental)": COMFYUI_WORKFLOW_DIR / "alphabet_poster_flux2_turbo_api.json",
    "FLUX 1 / legacy custom": COMFYUI_WORKFLOW_DIR / "alphabet_poster_flux_api.json",
    "SD 1.5 fallback": COMFYUI_WORKFLOW_DIR / "alphabet_poster_sd15_api.json",
}
DEFAULT_COMFYUI_WORKFLOW_PRESET = "FLUX 2 Klein 4B FP8 (recommended)"
DEFAULT_OUTPUT_DIR = os.getenv("ALPHABET_POSTER_OUTPUT_DIR", "/mnt/user/data/media/Photos/Rick")
REFERENCE_SAMPLES_DIR = Path(
    os.getenv("ALPHABET_POSTER_REFERENCE_DIR", str(Path(__file__).with_name("reference_samples")))
)
REFERENCE_IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp"}
POSTGRES_DSN = os.getenv("POSTGRES_DSN", "")
DB_SCHEMA = "alphabet_poster"
FEEDBACK_TAGS = [
    "keeper",
    "readable_letter",
    "correct_word",
    "good_caption_text",
    "friendly_character",
    "clean_background",
    "strong_contrast",
    "good_style_match",
    "wrong_letter",
    "wrong_object",
    "misspelled_text",
    "too_busy",
    "too_dark",
    "not_kid_friendly",
]
VARIANT_NUDGES = [
    "Use balanced composition, one large readable letter, and a simple friendly subject.",
    "Emphasize clean worksheet-style layout, extra readable caption text, and uncluttered white space.",
    "Make the character more expressive and playful while keeping the letter and caption easy to read.",
    "Use stronger contrast, simpler shapes, and a preschool classroom poster feel.",
    "Keep the object very literal and centered, with no extra objects competing for attention.",
]


def parse_size(size: str) -> Tuple[int, int]:
    w_str, h_str = size.lower().split("x")
    return int(w_str), int(h_str)


def slugify(value: str, fallback: str = "reference") -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", value.lower()).strip("_")
    return slug or fallback


@contextmanager
def db_connection() -> Iterator[psycopg.Connection | None]:
    if not POSTGRES_DSN:
        yield None
        return
    try:
        with psycopg.connect(POSTGRES_DSN, row_factory=dict_row) as conn:
            yield conn
    except psycopg.Error as exc:
        st.warning(f"Postgres unavailable; continuing without saving learning data: {exc}")
        yield None


def init_db() -> None:
    with db_connection() as conn:
        if conn is None:
            return
        with conn.cursor() as cur:
            cur.execute(f"CREATE SCHEMA IF NOT EXISTS {DB_SCHEMA}")
            cur.execute(
                f"""
                CREATE TABLE IF NOT EXISTS {DB_SCHEMA}.reference_samples (
                    id BIGSERIAL PRIMARY KEY,
                    file_name TEXT NOT NULL UNIQUE,
                    description TEXT NOT NULL,
                    file_path TEXT NOT NULL,
                    content_sha256 TEXT NOT NULL,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
                )
                """
            )
            cur.execute(
                f"""
                CREATE TABLE IF NOT EXISTS {DB_SCHEMA}.poster_generations (
                    id BIGSERIAL PRIMARY KEY,
                    generation_key TEXT NOT NULL UNIQUE,
                    letter TEXT NOT NULL,
                    word TEXT NOT NULL,
                    style_key TEXT NOT NULL,
                    backend TEXT NOT NULL,
                    workflow_preset TEXT,
                    size TEXT NOT NULL,
                    prompt TEXT NOT NULL,
                    file_path TEXT NOT NULL,
                    image_sha256 TEXT NOT NULL,
                    rating INTEGER CHECK (rating BETWEEN 1 AND 5),
                    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    rated_at TIMESTAMPTZ
                )
                """
            )
            cur.execute(
                f"""
                CREATE INDEX IF NOT EXISTS poster_generations_rating_idx
                ON {DB_SCHEMA}.poster_generations (rating)
                """
            )
            cur.execute(
                f"""
                ALTER TABLE {DB_SCHEMA}.poster_generations
                ADD COLUMN IF NOT EXISTS run_key TEXT,
                ADD COLUMN IF NOT EXISTS variant_index INTEGER,
                ADD COLUMN IF NOT EXISTS feedback_tags TEXT[] NOT NULL DEFAULT '{{}}',
                ADD COLUMN IF NOT EXISTS feedback_notes TEXT,
                ADD COLUMN IF NOT EXISTS is_winner BOOLEAN NOT NULL DEFAULT false
                """
            )
            cur.execute(
                f"""
                CREATE TABLE IF NOT EXISTS {DB_SCHEMA}.generation_runs (
                    id BIGSERIAL PRIMARY KEY,
                    run_key TEXT NOT NULL UNIQUE,
                    backend TEXT NOT NULL,
                    style_key TEXT NOT NULL,
                    size TEXT NOT NULL,
                    workflow_preset TEXT,
                    requested_variant_count INTEGER NOT NULL DEFAULT 1,
                    learning_hint TEXT NOT NULL DEFAULT '',
                    reference_style_text TEXT NOT NULL DEFAULT '',
                    recommender_json JSONB NOT NULL DEFAULT '{{}}'::jsonb,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
                )
                """
            )
            cur.execute(
                f"""
                CREATE TABLE IF NOT EXISTS {DB_SCHEMA}.workflow_settings (
                    id BIGSERIAL PRIMARY KEY,
                    settings_key TEXT NOT NULL UNIQUE,
                    backend TEXT NOT NULL,
                    workflow_preset TEXT,
                    model TEXT,
                    size TEXT NOT NULL,
                    settings_json JSONB NOT NULL DEFAULT '{{}}'::jsonb,
                    workflow_json JSONB,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
                )
                """
            )
            cur.execute(
                f"""
                CREATE TABLE IF NOT EXISTS {DB_SCHEMA}.generation_variants (
                    id BIGSERIAL PRIMARY KEY,
                    variant_key TEXT NOT NULL UNIQUE,
                    run_key TEXT NOT NULL REFERENCES {DB_SCHEMA}.generation_runs (run_key) ON DELETE CASCADE,
                    generation_key TEXT NOT NULL UNIQUE,
                    letter TEXT NOT NULL,
                    word TEXT NOT NULL,
                    variant_index INTEGER NOT NULL,
                    prompt TEXT NOT NULL,
                    file_path TEXT NOT NULL,
                    image_sha256 TEXT NOT NULL,
                    workflow_setting_key TEXT REFERENCES {DB_SCHEMA}.workflow_settings (settings_key),
                    comfyui_prompt_id TEXT,
                    final_workflow_json JSONB,
                    runtime_settings_json JSONB NOT NULL DEFAULT '{{}}'::jsonb,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
                )
                """
            )
            cur.execute(
                f"""
                CREATE TABLE IF NOT EXISTS {DB_SCHEMA}.generation_feedback (
                    id BIGSERIAL PRIMARY KEY,
                    generation_key TEXT NOT NULL UNIQUE,
                    rating INTEGER CHECK (rating BETWEEN 1 AND 5),
                    tags TEXT[] NOT NULL DEFAULT '{{}}',
                    notes TEXT NOT NULL DEFAULT '',
                    is_winner BOOLEAN NOT NULL DEFAULT false,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
                )
                """
            )
            cur.execute(
                f"""
                CREATE TABLE IF NOT EXISTS {DB_SCHEMA}.model_recommendations (
                    id BIGSERIAL PRIMARY KEY,
                    recommendation_key TEXT NOT NULL UNIQUE,
                    prompt_hint TEXT NOT NULL,
                    recommendation_json JSONB NOT NULL DEFAULT '{{}}'::jsonb,
                    sample_count INTEGER NOT NULL DEFAULT 0,
                    created_at TIMESTAMPTZ NOT NULL DEFAULT now()
                )
                """
            )
            cur.execute(
                f"""
                CREATE INDEX IF NOT EXISTS generation_feedback_rating_idx
                ON {DB_SCHEMA}.generation_feedback (rating)
                """
            )


def save_reference_sample_record(file_name: str, description: str, file_path: Path, content: bytes) -> None:
    with db_connection() as conn:
        if conn is None:
            return
        with conn.cursor() as cur:
            cur.execute(
                f"""
                INSERT INTO {DB_SCHEMA}.reference_samples
                    (file_name, description, file_path, content_sha256)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (file_name) DO UPDATE SET
                    description = EXCLUDED.description,
                    file_path = EXCLUDED.file_path,
                    content_sha256 = EXCLUDED.content_sha256
                """,
                (file_name, description, str(file_path), hashlib.sha256(content).hexdigest()),
            )


def save_generation_record(generation: dict[str, Any]) -> None:
    with db_connection() as conn:
        if conn is None:
            return
        with conn.cursor() as cur:
            cur.execute(
                f"""
                INSERT INTO {DB_SCHEMA}.poster_generations
                    (
                        generation_key, letter, word, style_key, backend, workflow_preset, size, prompt,
                        file_path, image_sha256, run_key, variant_index
                    )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (generation_key) DO UPDATE SET
                    file_path = EXCLUDED.file_path,
                    image_sha256 = EXCLUDED.image_sha256,
                    run_key = EXCLUDED.run_key,
                    variant_index = EXCLUDED.variant_index
                """,
                (
                    generation["generation_key"],
                    generation["letter"],
                    generation["word"],
                    generation["style_key"],
                    generation["backend"],
                    generation.get("workflow_preset"),
                    generation["size"],
                    generation["prompt"],
                    generation["file_path"],
                    generation["image_sha256"],
                    generation.get("run_key"),
                    generation.get("variant_index"),
                ),
            )


def make_json_key(prefix: str, payload: dict[str, Any]) -> str:
    encoded = json.dumps(payload, sort_keys=True, default=str).encode("utf-8")
    return f"{prefix}_{hashlib.sha256(encoded).hexdigest()[:24]}"


def save_generation_run(run: dict[str, Any]) -> None:
    with db_connection() as conn:
        if conn is None:
            return
        with conn.cursor() as cur:
            cur.execute(
                f"""
                INSERT INTO {DB_SCHEMA}.generation_runs
                    (
                        run_key, backend, style_key, size, workflow_preset, requested_variant_count,
                        learning_hint, reference_style_text, recommender_json
                    )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (run_key) DO NOTHING
                """,
                (
                    run["run_key"],
                    run["backend"],
                    run["style_key"],
                    run["size"],
                    run.get("workflow_preset"),
                    run["requested_variant_count"],
                    run.get("learning_hint", ""),
                    run.get("reference_style_text", ""),
                    Jsonb(run.get("recommender_json", {})),
                ),
            )


def save_workflow_settings(settings: dict[str, Any]) -> None:
    with db_connection() as conn:
        if conn is None:
            return
        with conn.cursor() as cur:
            cur.execute(
                f"""
                INSERT INTO {DB_SCHEMA}.workflow_settings
                    (settings_key, backend, workflow_preset, model, size, settings_json, workflow_json)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (settings_key) DO UPDATE SET
                    settings_json = EXCLUDED.settings_json,
                    workflow_json = EXCLUDED.workflow_json
                """,
                (
                    settings["settings_key"],
                    settings["backend"],
                    settings.get("workflow_preset"),
                    settings.get("model"),
                    settings["size"],
                    Jsonb(settings.get("settings_json", {})),
                    Jsonb(settings["workflow_json"]) if settings.get("workflow_json") is not None else None,
                ),
            )


def save_generation_variant(variant: dict[str, Any]) -> None:
    with db_connection() as conn:
        if conn is None:
            return
        with conn.cursor() as cur:
            cur.execute(
                f"""
                INSERT INTO {DB_SCHEMA}.generation_variants
                    (
                        variant_key, run_key, generation_key, letter, word, variant_index, prompt,
                        file_path, image_sha256, workflow_setting_key, comfyui_prompt_id,
                        final_workflow_json, runtime_settings_json
                    )
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (variant_key) DO UPDATE SET
                    file_path = EXCLUDED.file_path,
                    image_sha256 = EXCLUDED.image_sha256,
                    comfyui_prompt_id = EXCLUDED.comfyui_prompt_id,
                    final_workflow_json = EXCLUDED.final_workflow_json,
                    runtime_settings_json = EXCLUDED.runtime_settings_json
                """,
                (
                    variant["variant_key"],
                    variant["run_key"],
                    variant["generation_key"],
                    variant["letter"],
                    variant["word"],
                    variant["variant_index"],
                    variant["prompt"],
                    variant["file_path"],
                    variant["image_sha256"],
                    variant.get("workflow_setting_key"),
                    variant.get("comfyui_prompt_id"),
                    Jsonb(variant["final_workflow_json"]) if variant.get("final_workflow_json") is not None else None,
                    Jsonb(variant.get("runtime_settings_json", {})),
                ),
            )


def save_feedback(generation_key: str, rating: int, tags: list[str], notes: str, is_winner: bool) -> None:
    with db_connection() as conn:
        if conn is None:
            return
        with conn.cursor() as cur:
            cur.execute(
                f"""
                UPDATE {DB_SCHEMA}.poster_generations
                SET
                    rating = %s,
                    feedback_tags = %s,
                    feedback_notes = %s,
                    is_winner = %s,
                    rated_at = now()
                WHERE generation_key = %s
                """,
                (rating, tags, notes, is_winner, generation_key),
            )
            cur.execute(
                f"""
                INSERT INTO {DB_SCHEMA}.generation_feedback
                    (generation_key, rating, tags, notes, is_winner)
                VALUES (%s, %s, %s, %s, %s)
                ON CONFLICT (generation_key) DO UPDATE SET
                    rating = EXCLUDED.rating,
                    tags = EXCLUDED.tags,
                    notes = EXCLUDED.notes,
                    is_winner = EXCLUDED.is_winner,
                    updated_at = now()
                """,
                (generation_key, rating, tags, notes, is_winner),
            )


def save_recommendation(recommendation: dict[str, Any]) -> None:
    if not recommendation.get("prompt_hint"):
        return
    with db_connection() as conn:
        if conn is None:
            return
        with conn.cursor() as cur:
            cur.execute(
                f"""
                INSERT INTO {DB_SCHEMA}.model_recommendations
                    (recommendation_key, prompt_hint, recommendation_json, sample_count)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (recommendation_key) DO UPDATE SET
                    prompt_hint = EXCLUDED.prompt_hint,
                    recommendation_json = EXCLUDED.recommendation_json,
                    sample_count = EXCLUDED.sample_count,
                    created_at = now()
                """,
                (
                    recommendation["recommendation_key"],
                    recommendation["prompt_hint"],
                    Jsonb(recommendation),
                    recommendation.get("sample_count", 0),
                ),
            )


def load_preference_recommendation() -> dict[str, Any]:
    with db_connection() as conn:
        if conn is None:
            return {}
        with conn.cursor() as cur:
            cur.execute(
                f"""
                SELECT
                    COUNT(DISTINCT g.generation_key) FILTER (
                        WHERE COALESCE(f.rating, g.rating) >= 4 OR COALESCE(f.is_winner, false)
                    ) AS liked_count,
                    COUNT(DISTINCT g.generation_key) FILTER (WHERE COALESCE(f.rating, g.rating) <= 2) AS disliked_count,
                    array_remove(array_agg(DISTINCT g.style_key) FILTER (
                        WHERE COALESCE(f.rating, g.rating) >= 4 OR COALESCE(f.is_winner, false)
                    ), NULL) AS liked_styles,
                    array_remove(array_agg(DISTINCT g.workflow_preset) FILTER (
                        WHERE COALESCE(f.rating, g.rating) >= 4 OR COALESCE(f.is_winner, false)
                    ), NULL) AS liked_workflows,
                    array_remove(array_agg(DISTINCT unnest_tags.tag) FILTER (
                        WHERE COALESCE(f.rating, g.rating) >= 4 OR COALESCE(f.is_winner, false)
                    ), NULL) AS liked_tags,
                    array_remove(array_agg(DISTINCT unnest_tags.tag) FILTER (
                        WHERE COALESCE(f.rating, g.rating) <= 2
                    ), NULL) AS disliked_tags
                FROM {DB_SCHEMA}.poster_generations g
                LEFT JOIN {DB_SCHEMA}.generation_feedback f
                    ON f.generation_key = g.generation_key
                LEFT JOIN LATERAL unnest(COALESCE(f.tags, g.feedback_tags, '{{}}'::text[])) AS unnest_tags(tag)
                    ON true
                WHERE COALESCE(f.rating, g.rating) IS NOT NULL
                """
            )
            row = cur.fetchone() or {}

    liked_count = row.get("liked_count") or 0
    disliked_count = row.get("disliked_count") or 0
    liked_styles = row.get("liked_styles") or []
    liked_workflows = row.get("liked_workflows") or []
    liked_tags = row.get("liked_tags") or []
    disliked_tags = row.get("disliked_tags") or []
    sample_count = liked_count + disliked_count
    if sample_count < 5:
        return {}

    style_text = ", ".join(liked_styles[:3]) if liked_styles else "the higher-rated examples"
    workflow_text = ", ".join(liked_workflows[:2]) if liked_workflows else ""
    liked_trait_text = ", ".join(tag.replace("_", " ") for tag in liked_tags[:6])
    disliked_trait_text = ", ".join(tag.replace("_", " ") for tag in disliked_tags[:6])
    prompt_hint = (
        f" Rick's previous ratings favor posters in these styles: {style_text}. "
        "Prioritize clean readable letters, friendly expressive character art, simple backgrounds, "
        "strong contrast, and accurate caption text."
    )
    if liked_trait_text:
        prompt_hint += f" Lean into traits Rick marked positively: {liked_trait_text}."
    if disliked_trait_text:
        prompt_hint += f" Avoid traits Rick marked negatively: {disliked_trait_text}."

    recommendation = {
        "recommendation_key": make_json_key(
            "rec",
            {
                "liked_styles": liked_styles,
                "liked_workflows": liked_workflows,
                "liked_tags": liked_tags,
                "disliked_tags": disliked_tags,
                "sample_count": sample_count,
            },
        ),
        "prompt_hint": prompt_hint,
        "recommended_styles": liked_styles[:3],
        "recommended_workflows": liked_workflows[:2],
        "positive_tags": liked_tags[:8],
        "negative_tags": disliked_tags[:8],
        "recommended_workflow_preset": liked_workflows[0] if liked_workflows else "",
        "sample_count": sample_count,
    }
    if workflow_text:
        recommendation["summary"] = f"Top rated workflow presets: {workflow_text}"
    save_recommendation(recommendation)
    return recommendation


def workflow_has_prompt_placeholder(workflow: Dict[str, Any]) -> bool:
    for _, node in workflow.items():
        if not isinstance(node, dict):
            continue
        inputs = node.get("inputs")
        if not isinstance(inputs, dict):
            continue
        text = inputs.get("text")
        if isinstance(text, str) and COMFYUI_PROMPT_PLACEHOLDER in text:
            return True
    return False


def replace_prompt_in_workflow(workflow: Dict[str, Any], prompt: str) -> Dict[str, Any]:
    wf = copy.deepcopy(workflow)
    for _, node in wf.items():
        if not isinstance(node, dict):
            continue
        inputs = node.get("inputs")
        if not isinstance(inputs, dict):
            continue
        if "text" in inputs and isinstance(inputs["text"], str):
            inputs["text"] = inputs["text"].replace(COMFYUI_PROMPT_PLACEHOLDER, prompt)
    return wf


def set_workflow_image_size(workflow: Dict[str, Any], width: int, height: int) -> Dict[str, Any]:
    wf = copy.deepcopy(workflow)
    size_nodes = {"EmptyLatentImage", "EmptySD3LatentImage", "EmptyFlux2LatentImage", "Flux2Scheduler"}
    for _, node in wf.items():
        if not isinstance(node, dict) or node.get("class_type") not in size_nodes:
            continue
        inputs = node.get("inputs")
        if not isinstance(inputs, dict):
            continue
        if "width" in inputs and "height" in inputs:
            inputs["width"] = width
            inputs["height"] = height
    return wf


def set_workflow_runtime_values(workflow: Dict[str, Any]) -> tuple[Dict[str, Any], dict[str, Any]]:
    wf = copy.deepcopy(workflow)
    run_id = time.time_ns()
    runtime_settings: dict[str, Any] = {"run_id": run_id, "seeds": {}, "filename_prefixes": {}}
    for node_id, node in wf.items():
        if not isinstance(node, dict):
            continue
        inputs = node.get("inputs")
        if not isinstance(inputs, dict):
            continue
        if node.get("class_type") == "RandomNoise" and "noise_seed" in inputs:
            seed = run_id % 1_000_000_000_000_000
            inputs["noise_seed"] = seed
            runtime_settings["seeds"][node_id] = seed
        if node.get("class_type") == "KSampler" and "seed" in inputs:
            seed = run_id % 1_000_000_000_000_000
            inputs["seed"] = seed
            runtime_settings["seeds"][node_id] = seed
        if node.get("class_type") == "SaveImage" and "filename_prefix" in inputs:
            inputs["filename_prefix"] = f"{inputs['filename_prefix']}_{run_id}_{node_id}"
            runtime_settings["filename_prefixes"][node_id] = inputs["filename_prefix"]
    return wf, runtime_settings


def load_comfyui_workflow_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except OSError:
        return ""


def load_reference_samples() -> list[tuple[Path, str]]:
    if not REFERENCE_SAMPLES_DIR.is_dir():
        return []

    descriptions: dict[str, str] = {}
    readme_path = REFERENCE_SAMPLES_DIR / "README.md"
    if readme_path.is_file():
        for raw_line in readme_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or " - " not in line:
                continue
            file_name, description = line.split(" - ", 1)
            descriptions[file_name.strip()] = description.strip()

    samples = []
    for path in sorted(REFERENCE_SAMPLES_DIR.iterdir()):
        if not path.is_file() or path.suffix.lower() not in REFERENCE_IMAGE_EXTENSIONS:
            continue
        samples.append((path, descriptions.get(path.name, path.stem.replace("_", " "))))
    return samples


def upsert_reference_description(file_name: str, description: str) -> None:
    REFERENCE_SAMPLES_DIR.mkdir(parents=True, exist_ok=True)
    readme_path = REFERENCE_SAMPLES_DIR / "README.md"
    descriptions: dict[str, str] = {}
    if readme_path.is_file():
        for raw_line in readme_path.read_text(encoding="utf-8").splitlines():
            line = raw_line.strip()
            if not line or " - " not in line:
                continue
            existing_file, existing_description = line.split(" - ", 1)
            descriptions[existing_file.strip()] = existing_description.strip()
    descriptions[file_name] = description
    readme_path.write_text(
        "\n".join(f"{name} - {desc}" for name, desc in sorted(descriptions.items())) + "\n",
        encoding="utf-8",
    )


def save_uploaded_reference(uploaded_file: Any, description: str) -> Path:
    content = uploaded_file.getvalue()
    suffix = Path(uploaded_file.name).suffix.lower()
    if suffix not in REFERENCE_IMAGE_EXTENSIONS:
        raise ValueError("Reference image must be PNG, JPG, JPEG, or WEBP.")

    stem = slugify(Path(uploaded_file.name).stem)
    digest = hashlib.sha256(content).hexdigest()[:10]
    file_name = f"{stem}_{digest}{suffix}"
    file_path = REFERENCE_SAMPLES_DIR / file_name
    REFERENCE_SAMPLES_DIR.mkdir(parents=True, exist_ok=True)
    file_path.write_bytes(content)
    upsert_reference_description(file_name, description or stem.replace("_", " "))
    save_reference_sample_record(file_name, description or stem.replace("_", " "), file_path, content)
    return file_path


def build_reference_style_text(reference_samples: list[tuple[Path, str]]) -> str:
    if not reference_samples:
        return ""

    return (
        " Match the reference sample visual style and layout only: simple square children's alphabet poster, "
        "friendly cartoon subject, bright clean colors, uncluttered background, one prominent letter "
        "integrated with the requested object, playful preschool worksheet feel. "
        "Draw only the requested letter and requested word subject; do not add objects or animals from reference samples."
    )


def build_variant_text(variant_index: int, total_variants: int) -> str:
    if total_variants <= 1:
        return ""
    nudge = VARIANT_NUDGES[(variant_index - 1) % len(VARIANT_NUDGES)]
    return f" Variant {variant_index} of {total_variants}: {nudge}"


def build_workflow_settings_payload(
    backend: str,
    workflow_preset: str | None,
    model: str,
    size: str,
    workflow: dict[str, Any] | None,
) -> dict[str, Any]:
    settings_json = {
        "backend": backend,
        "workflow_preset": workflow_preset,
        "model": model,
        "size": size,
    }
    settings_key = make_json_key(
        "wf",
        {
            "backend": backend,
            "workflow_preset": workflow_preset,
            "model": model,
            "size": size,
            "workflow": workflow,
        },
    )
    return {
        "settings_key": settings_key,
        "backend": backend,
        "workflow_preset": workflow_preset,
        "model": model,
        "size": size,
        "settings_json": settings_json,
        "workflow_json": workflow,
    }


def fetch_comfy_image(api_base: str, image_ref: Dict[str, Any]) -> bytes:
    qs = urlencode(
        {
            "filename": image_ref.get("filename", ""),
            "subfolder": image_ref.get("subfolder", ""),
            "type": image_ref.get("type", "output"),
        }
    )
    url = f"{api_base.rstrip('/')}/view?{qs}"
    response = requests.get(url, timeout=180)
    response.raise_for_status()
    return response.content


def generate_with_comfyui(
    api_base: str,
    workflow: Dict[str, Any],
    prompt: str,
    width: int,
    height: int,
    timeout_sec: int = 240,
) -> dict[str, Any]:
    if not workflow_has_prompt_placeholder(workflow):
        raise RuntimeError(
            f"ComfyUI workflow must include {COMFYUI_PROMPT_PLACEHOLDER} in the positive prompt text."
        )

    final_workflow = replace_prompt_in_workflow(workflow, prompt)
    final_workflow = set_workflow_image_size(final_workflow, width, height)
    final_workflow, runtime_settings = set_workflow_runtime_values(final_workflow)
    submit_url = f"{api_base.rstrip('/')}/prompt"
    submit = requests.post(submit_url, json={"prompt": final_workflow}, timeout=60)
    submit.raise_for_status()
    payload = submit.json()
    prompt_id = payload.get("prompt_id")
    if not prompt_id:
        raise RuntimeError(f"ComfyUI did not return prompt_id: {payload}")

    history_url = f"{api_base.rstrip('/')}/history/{prompt_id}"
    start = time.time()
    while time.time() - start < timeout_sec:
        hist_resp = requests.get(history_url, timeout=60)
        hist_resp.raise_for_status()
        hist_data = hist_resp.json()
        prompt_hist = hist_data.get(prompt_id)
        if prompt_hist and "outputs" in prompt_hist:
            status = prompt_hist.get("status", {})
            if status.get("status_str") == "error":
                for msg_type, msg_payload in status.get("messages", []):
                    if msg_type == "execution_error" and isinstance(msg_payload, dict):
                        detail = msg_payload.get("exception_message") or msg_payload.get("exception_type")
                        if detail:
                            raise RuntimeError(f"ComfyUI workflow failed: {detail}")
                raise RuntimeError("ComfyUI workflow failed; check the ComfyUI logs for details.")
            outputs = prompt_hist["outputs"]
            for _, out_node in outputs.items():
                images = out_node.get("images", [])
                if images:
                    return {
                        "image_bytes": fetch_comfy_image(api_base, images[0]),
                        "comfyui_prompt_id": prompt_id,
                        "final_workflow_json": final_workflow,
                        "runtime_settings_json": runtime_settings,
                    }
            raise RuntimeError("ComfyUI completed but no images were found in outputs.")
        time.sleep(1.0)

    raise TimeoutError(f"ComfyUI generation timed out after {timeout_sec} seconds.")


def render_rating_controls(generation: dict[str, Any]) -> None:
    current_rating = int(
        st.session_state.get(f"rating_{generation['generation_key']}", generation.get("rating") or 0)
    )
    current_tags = generation.get("feedback_tags") or []
    current_notes = generation.get("feedback_notes") or ""
    current_winner = bool(generation.get("is_winner", False))
    rating = st.radio(
        "Rick's Rating",
        [1, 2, 3, 4, 5],
        index=current_rating - 1 if current_rating else 2,
        horizontal=True,
        format_func=lambda value: f"{value} star" if value == 1 else f"{value} stars",
        key=f"rating_input_{generation['generation_key']}",
    )
    tags = st.multiselect(
        "Feedback Tags",
        FEEDBACK_TAGS,
        default=current_tags,
        key=f"feedback_tags_{generation['generation_key']}",
    )
    is_winner = st.checkbox(
        "Best variant / keeper",
        value=current_winner,
        key=f"winner_{generation['generation_key']}",
    )
    notes = st.text_area(
        "Feedback Notes",
        value=current_notes,
        key=f"feedback_notes_{generation['generation_key']}",
        height=80,
        placeholder="Optional notes, e.g. caption is perfect but background is too busy",
    )
    if st.button("Save Rating", key=f"save_rating_{generation['generation_key']}"):
        st.session_state[f"rating_{generation['generation_key']}"] = rating
        generation["rating"] = rating
        generation["feedback_tags"] = tags
        generation["feedback_notes"] = notes
        generation["is_winner"] = is_winner
        save_feedback(generation["generation_key"], rating, tags, notes, is_winner)
        st.success("Feedback saved.")


def render_generated_gallery() -> None:
    generations = st.session_state.get("generated_posters", [])
    if not generations:
        return

    st.subheader("Generated Posters")
    for generation in reversed(generations):
        cols = st.columns([1, 2])
        with cols[0]:
            st.image(generation["file_path"], caption=f"{generation['letter']}: {generation['word']}", width=220)
        with cols[1]:
            st.code(generation["file_path"])
            render_rating_controls(generation)


def main() -> None:
    st.set_page_config(page_title="Alphabet Poster Studio", layout="wide")
    init_db()
    st.session_state.setdefault("generated_posters", [])
    preference_recommendation = load_preference_recommendation()
    st.title("Alphabet Poster Studio")

    with st.sidebar:
        backend = st.selectbox(
            "Backend",
            ["LiteLLM / OpenAI-compatible", "ComfyUI"],
            index=1,
        )
        style_options = sorted(STYLE_PRESETS.keys())
        recommended_style = next(
            (style for style in preference_recommendation.get("recommended_styles", []) if style in style_options),
            style_options[0],
        )
        style_key = st.selectbox(
            "Style",
            style_options,
            index=style_options.index(recommended_style),
        )
        size = st.selectbox("Image Size", ["512x512", "768x768", "1024x1024"], index=2)
        output_dir = st.text_input("Output Folder", value=DEFAULT_OUTPUT_DIR)
        generate_variants = st.checkbox("Generate Variants", value=False)
        variant_count = st.slider(
            "Variants Per Letter",
            min_value=1,
            max_value=5,
            value=3,
            disabled=not generate_variants,
        )
        reference_samples = load_reference_samples()
        use_reference_samples = st.checkbox(
            "Use Reference Samples",
            value=bool(reference_samples),
            disabled=not reference_samples,
        )
        with st.expander("Add Reference Image"):
            uploaded_reference = st.file_uploader(
                "Reference Image",
                type=sorted(ext.lstrip(".") for ext in REFERENCE_IMAGE_EXTENSIONS),
            )
            reference_description = st.text_input(
                "Description",
                placeholder="cartoon alligator holding a lowercase a",
            )
            if st.button("Save Reference Image", disabled=uploaded_reference is None):
                try:
                    saved_path = save_uploaded_reference(uploaded_reference, reference_description)
                    st.success(f"Saved {saved_path.name}")
                    st.rerun()
                except Exception as exc:  # noqa: BLE001
                    st.error(f"Could not save reference image: {exc}")
        if reference_samples:
            with st.expander("Reference Samples"):
                for sample_path, description in reference_samples:
                    st.image(str(sample_path), caption=description, width="stretch")

    col_left, col_right = st.columns([1.1, 1.4])

    with col_left:
        st.subheader("Letter Words")
        st.caption("Fill only the letters you want. Blank letters are skipped.")
        rows = {}
        letters = list(string.ascii_uppercase)
        for i in range(0, len(letters), 4):
            cols = st.columns(4)
            for j, col in enumerate(cols):
                idx = i + j
                if idx >= len(letters):
                    break
                letter = letters[idx]
                rows[letter] = col.text_input(letter, key=f"word_{letter}")

    with col_right:
        st.subheader("Backend Settings")
        workflow_preset = None
        if backend == "LiteLLM / OpenAI-compatible":
            api_base = st.text_input("API Base", value="http://localhost:4000")
            api_key = st.text_input("API Key", value="sk-local", type="password")
            model = st.text_input("Model", value="gpt-image-1")
            comfy_base = None
            comfy_workflow = None
        else:
            comfy_base = st.text_input("ComfyUI API Base", value=COMFYUI_DEFAULT_API_BASE)
            workflow_options = list(COMFYUI_WORKFLOW_PRESETS.keys())
            recommended_workflow = preference_recommendation.get("recommended_workflow_preset")
            workflow_default = (
                recommended_workflow if recommended_workflow in workflow_options else DEFAULT_COMFYUI_WORKFLOW_PRESET
            )
            workflow_preset = st.selectbox(
                "Workflow Preset",
                workflow_options,
                index=workflow_options.index(workflow_default),
            )
            if st.button("Test ComfyUI Connection"):
                try:
                    stats = requests.get(f"{comfy_base.rstrip('/')}/system_stats", timeout=10)
                    stats.raise_for_status()
                    st.success("Connected to ComfyUI.")
                except requests.RequestException as exc:
                    st.error(f"Could not connect to ComfyUI: {exc}")
            st.caption(
                "Paste a full API-format workflow JSON exported from ComfyUI. "
                f"Put {COMFYUI_PROMPT_PLACEHOLDER} in the positive prompt text."
            )
            workflow_text = st.text_area(
                "ComfyUI Workflow JSON",
                value=load_comfyui_workflow_text(COMFYUI_WORKFLOW_PRESETS[workflow_preset]),
                height=260,
                key=f"comfy_workflow_json_{workflow_preset}",
                placeholder='Paste API workflow JSON here. The positive prompt should contain "{{PROMPT}}".',
            )
            api_base = ""
            api_key = ""
            model = ""
            try:
                comfy_workflow = json.loads(workflow_text) if workflow_text.strip() else None
                if comfy_workflow and not workflow_has_prompt_placeholder(comfy_workflow):
                    st.warning("Workflow JSON is missing {{PROMPT}} in a text input.")
            except json.JSONDecodeError as exc:
                st.error(f"Workflow JSON is invalid: {exc}")
                comfy_workflow = None

        preference_hint = preference_recommendation.get("prompt_hint", "")
        use_learning_hint = st.checkbox(
            "Use Rick's Ratings To Guide New Posters",
            value=bool(preference_hint),
            disabled=not bool(preference_hint),
        )
        if preference_hint:
            st.caption(
                f"Rating guidance is based on {preference_recommendation.get('sample_count', 0)} rated posters."
            )
            if preference_recommendation.get("summary"):
                st.caption(preference_recommendation["summary"])

    generate_clicked = st.button("Generate Posters", type="primary", use_container_width=True)

    if generate_clicked:
        letter_words = {k: v.strip() for k, v in rows.items() if v.strip()}
        if not letter_words:
            st.warning("Add at least one letter-word pair first.")
            return

        out_path = Path(output_dir)
        out_path.mkdir(parents=True, exist_ok=True)
        progress = st.progress(0)
        status = st.empty()
        failures = []
        reference_style_text = (
            build_reference_style_text(reference_samples) if use_reference_samples else ""
        )
        learning_text = preference_hint if use_learning_hint else ""
        active_variant_count = variant_count if generate_variants else 1
        run_key = make_json_key(
            "run",
            {
                "started_at": time.time_ns(),
                "letters": letter_words,
                "backend": backend,
                "style_key": style_key,
                "size": size,
                "workflow_preset": workflow_preset,
                "variant_count": active_variant_count,
            },
        )
        save_generation_run(
            {
                "run_key": run_key,
                "backend": backend,
                "style_key": style_key,
                "size": size,
                "workflow_preset": workflow_preset,
                "requested_variant_count": active_variant_count,
                "learning_hint": learning_text,
                "reference_style_text": reference_style_text,
                "recommender_json": preference_recommendation,
            }
        )
        workflow_settings = build_workflow_settings_payload(
            backend=backend,
            workflow_preset=workflow_preset,
            model=model,
            size=size,
            workflow=comfy_workflow,
        )
        save_workflow_settings(workflow_settings)

        total_generations = len(letter_words) * active_variant_count
        completed_generations = 0
        for letter, word in letter_words.items():
            for variant_index in range(1, active_variant_count + 1):
                try:
                    prompt = (
                        build_prompt(letter, word, style_key)
                        + reference_style_text
                        + learning_text
                        + build_variant_text(variant_index, active_variant_count)
                    )
                    timestamp = time.strftime("%Y%m%d_%H%M%S")
                    file_name = (
                        f"{letter}_{slugify(word, 'word')}_v{variant_index}_{timestamp}_{time.time_ns()}.png"
                    )
                    file_path = out_path / file_name
                    status.write(f"Generating {letter}: {word} (variant {variant_index}/{active_variant_count})")
                    if backend == "LiteLLM / OpenAI-compatible":
                        image_bytes = generate_image(
                            api_base=api_base,
                            api_key=api_key,
                            model=model,
                            prompt=prompt,
                            size=size,
                        )
                        generation_meta = {
                            "comfyui_prompt_id": None,
                            "final_workflow_json": None,
                            "runtime_settings_json": {},
                        }
                    else:
                        if comfy_workflow is None:
                            raise RuntimeError("Paste a valid ComfyUI API workflow JSON first.")
                        generation_result = generate_with_comfyui(
                            api_base=comfy_base or COMFYUI_DEFAULT_API_BASE,
                            workflow=comfy_workflow,
                            prompt=prompt,
                            width=parse_size(size)[0],
                            height=parse_size(size)[1],
                        )
                        image_bytes = generation_result["image_bytes"]
                        generation_meta = {
                            "comfyui_prompt_id": generation_result.get("comfyui_prompt_id"),
                            "final_workflow_json": generation_result.get("final_workflow_json"),
                            "runtime_settings_json": generation_result.get("runtime_settings_json", {}),
                        }

                    file_path.write_bytes(image_bytes)
                    image_sha256 = hashlib.sha256(image_bytes).hexdigest()
                    generation = {
                        "generation_key": hashlib.sha256(
                            f"{time.time_ns()}:{letter}:{word}:{variant_index}:{file_path}".encode("utf-8")
                        ).hexdigest(),
                        "run_key": run_key,
                        "letter": letter,
                        "word": word,
                        "variant_index": variant_index,
                        "style_key": style_key,
                        "backend": backend,
                        "workflow_preset": workflow_preset,
                        "size": size,
                        "prompt": prompt,
                        "file_path": str(file_path),
                        "image_sha256": image_sha256,
                        "rating": None,
                        "feedback_tags": [],
                        "feedback_notes": "",
                        "is_winner": False,
                    }
                    save_generation_record(generation)
                    save_generation_variant(
                        {
                            "variant_key": make_json_key(
                                "variant",
                                {
                                    "run_key": run_key,
                                    "generation_key": generation["generation_key"],
                                    "file_path": str(file_path),
                                },
                            ),
                            "run_key": run_key,
                            "generation_key": generation["generation_key"],
                            "letter": letter,
                            "word": word,
                            "variant_index": variant_index,
                            "prompt": prompt,
                            "file_path": str(file_path),
                            "image_sha256": image_sha256,
                            "workflow_setting_key": workflow_settings["settings_key"],
                            **generation_meta,
                        }
                    )
                    st.session_state["generated_posters"].append(generation)
                except Exception as exc:  # noqa: BLE001
                    failures.append(f"{letter} ({word}) variant {variant_index}: {exc}")
                finally:
                    completed_generations += 1
                    progress.progress(completed_generations / total_generations)

        status.write("Done.")
        if failures:
            st.error("Some images failed:")
            for row in failures:
                st.write(f"- {row}")
        else:
            st.success(f"All posters generated in {out_path.resolve()}")

    render_generated_gallery()


if __name__ == "__main__":
    main()
