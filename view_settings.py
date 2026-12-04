"""Read and validate edits made by the plugin settings view."""

import json
import re
from copy import deepcopy
from pathlib import Path

from .breeze_client import VOICE_ID, BreezeError

SCHEMA = json.loads(Path(__file__).with_name("_conf_schema.json").read_text(encoding="utf-8"))
STRING_LIMITS = {"api_key": 4096, "model_id": 120, "instructions": 500}
RELOAD_KEYS = ("entry_points", "text_limits", "network", "audio_history", "diagnostics")


def settings_values(config: dict, schema: dict = SCHEMA) -> dict:
    values = {}
    for name, field in schema.items():
        if field.get("secret"):
            continue
        if field["type"] == "object":
            group = config.get(name)
            values[name] = settings_values(group if isinstance(group, dict) else {}, field["items"])
        else:
            values[name] = deepcopy(config.get(name, field["default"]))
    return values


def reload_values(config: dict) -> dict:
    values = settings_values(config, {name: SCHEMA[name] for name in RELOAD_KEYS})
    values["text_limits"].pop("preview_chars")
    return values


def validate_patch(changes: object, schema: dict = SCHEMA) -> dict:
    if not isinstance(changes, dict):
        raise BreezeError("请提交有效的配置对象。")
    patch = {}
    for name, value in changes.items():
        if name not in schema:
            raise BreezeError("配置表单包含未知选项，请刷新页面。")
        field = schema[name]
        if field["type"] == "object":
            patch[name] = validate_patch(value, field["items"])
        else:
            patch[name] = validate_value(name, field, value)
    return patch


def validate_value(name: str, field: dict, value: object):
    kind = field["type"]
    label = field["description"]
    if kind in {"string", "text"} and isinstance(value, str):
        value = value.strip()
        if "options" in field and value not in field["options"]:
            raise BreezeError(f"{label}请选择列表中的选项。")
        if name in STRING_LIMITS and len(value) > STRING_LIMITS[name]:
            raise BreezeError(f"{label}最多 {STRING_LIMITS[name]} 字符。")
        if name == "voice_id" and value and not VOICE_ID.fullmatch(value):
            raise BreezeError("请从音色库选择有效的音色。")
        if name == "language_code" and value and not re.fullmatch(r"[a-zA-Z]{2}", value):
            raise BreezeError("合成语言须填写两字母语言代码，例如 zh。")
        if name == "api_key" and any(not 33 <= ord(char) <= 126 for char in value):
            raise BreezeError("API Key 中包含无效字符。")
        return value.lower() if name == "language_code" else value
    if kind == "bool" and type(value) is bool:
        return value
    if kind in {"int", "float"}:
        bounds = field["slider"]
        valid_types = (int,) if kind == "int" else (int, float)
        if type(value) in valid_types and bounds["min"] <= value <= bounds["max"]:
            return value
        raise BreezeError(f"{label}须在 {bounds['min']} 至 {bounds['max']} 之间。")
    if kind == "list" and isinstance(value, list):
        options = field["options"]
        if all(isinstance(item, str) and item in options for item in value):
            return [option for option in options if option in value]
    raise BreezeError(f"{label}的值无效。")
