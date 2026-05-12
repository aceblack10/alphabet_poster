#!/usr/bin/env python3
"""
Alphabet poster generator.

Creates one image per letter using a user-supplied word and style, then writes
files into an output folder.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import string
from pathlib import Path
from typing import Dict, List

import requests


STYLE_PRESETS: Dict[str, str] = {
    "emoji": "bright emoji-style illustration, clean lines, kid-friendly, white background",
    "disney_like": "whimsical family-animation style, colorful, expressive, soft shading",
    "cartoon": "playful cartoon style, bold outlines, vivid colors",
    "silhouette": "high-contrast black silhouette style, simple composition, white background",
    "watercolor": "soft watercolor painting style, gentle tones, storybook feel",
    "pixel_art": "retro pixel art style, clear subject, simple background",
}


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Generate alphabet poster images.")
    parser.add_argument(
        "--api-base",
        default=os.getenv("IMAGE_API_BASE", "http://localhost:4000"),
        help="OpenAI-compatible API base URL (default: http://localhost:4000).",
    )
    parser.add_argument(
        "--api-key",
        default=os.getenv("IMAGE_API_KEY", "sk-local"),
        help="API key for the image endpoint.",
    )
    parser.add_argument(
        "--model",
        default=os.getenv("IMAGE_MODEL", "gpt-image-1"),
        help="Image model name served by your endpoint.",
    )
    parser.add_argument(
        "--size",
        default="1024x1024",
        help="Image size. Example: 1024x1024",
    )
    parser.add_argument(
        "--output-dir",
        default="alphabet_posters",
        help="Directory to save generated images.",
    )
    parser.add_argument(
        "--input-json",
        help="Optional JSON file mapping letters to words, e.g. {'A':'apple',...}.",
    )
    parser.add_argument(
        "--style",
        choices=sorted(STYLE_PRESETS.keys()),
        help="Style preset (skip menu if provided).",
    )
    return parser.parse_args()


def choose_style(cli_style: str | None) -> str:
    if cli_style:
        return cli_style

    print("\nChoose a style preset:")
    options = sorted(STYLE_PRESETS.keys())
    for idx, name in enumerate(options, start=1):
        print(f"  {idx}. {name}")

    while True:
        raw = input("Style number: ").strip()
        if raw.isdigit() and 1 <= int(raw) <= len(options):
            return options[int(raw) - 1]
        print("Please enter a valid style number.")


def get_letter_words(input_json: str | None) -> Dict[str, str]:
    if input_json:
        with open(input_json, "r", encoding="utf-8") as f:
            payload = json.load(f)
        out: Dict[str, str] = {}
        for letter in string.ascii_uppercase:
            value = str(payload.get(letter, "")).strip()
            if value:
                out[letter] = value
        return out

    print("\nEnter words for each letter. Leave blank to skip a letter.")
    letter_words: Dict[str, str] = {}
    for letter in string.ascii_uppercase:
        word = input(f"{letter}: ").strip()
        if word:
            letter_words[letter] = word
    return letter_words


def build_prompt(letter: str, word: str, style_key: str) -> str:
    style_text = STYLE_PRESETS[style_key]
    return (
        f"Create an educational alphabet poster image for children. "
        f"Feature a large uppercase letter '{letter}' and an illustration of '{word}' "
        f"that clearly starts with '{letter}'. "
        f"Include only this short caption text: '{letter} is for {word}'. "
        f"Style: {style_text}. Keep it clean, readable, and school-appropriate."
    )


def generate_image(
    api_base: str,
    api_key: str,
    model: str,
    prompt: str,
    size: str,
) -> bytes:
    url = f"{api_base.rstrip('/')}/v1/images/generations"
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
    }
    body = {
        "model": model,
        "prompt": prompt,
        "size": size,
    }
    response = requests.post(url, headers=headers, json=body, timeout=180)
    response.raise_for_status()
    payload = response.json()
    if not payload.get("data"):
        raise RuntimeError("No image data returned from API.")

    first = payload["data"][0]
    if "b64_json" in first:
        return base64.b64decode(first["b64_json"])
    if "url" in first:
        img_resp = requests.get(first["url"], timeout=180)
        img_resp.raise_for_status()
        return img_resp.content

    raise RuntimeError("Unsupported image response format.")


def main() -> None:
    args = parse_args()
    style_key = choose_style(args.style)
    letter_words = get_letter_words(args.input_json)

    if not letter_words:
        print("No letters provided. Exiting.")
        return

    out_dir = Path(args.output_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    print(f"\nGenerating {len(letter_words)} images in style: {style_key}")
    failures: List[str] = []

    for letter, word in letter_words.items():
        prompt = build_prompt(letter, word, style_key)
        file_name = f"{letter}_{word.lower().replace(' ', '_')}.png"
        out_path = out_dir / file_name

        try:
            image_bytes = generate_image(
                api_base=args.api_base,
                api_key=args.api_key,
                model=args.model,
                prompt=prompt,
                size=args.size,
            )
            out_path.write_bytes(image_bytes)
            print(f"Saved: {out_path}")
        except Exception as exc:  # noqa: BLE001
            failures.append(f"{letter} ({word}): {exc}")
            print(f"Failed: {letter} ({word})")

    print("\nDone.")
    if failures:
        print("Some letters failed:")
        for row in failures:
            print(f"  - {row}")


if __name__ == "__main__":
    main()
