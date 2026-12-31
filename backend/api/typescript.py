"""Writes the types of the API for the UI: python -m backend.api.typescript"""
from backend.settings import ROOT, Settings

from .app import create_app

FILE = ROOT / "frontend" / "src" / "api-types.ts"
SIMPLE = {"string": "string", "integer": "number", "number": "number", "boolean": "boolean", "null": "null"}


def as_type(schema: dict) -> str:
    if "$ref" in schema:
        return schema["$ref"].rsplit("/", 1)[1]
    if "enum" in schema:
        return " | ".join(f'"{value}"' for value in schema["enum"])
    if "anyOf" in schema:
        return " | ".join(as_type(option) for option in schema["anyOf"])
    if schema["type"] == "array":
        return f"Array<{as_type(schema['items'])}>"
    if schema["type"] == "object":
        return "Record<string, any>"
    return SIMPLE[schema["type"]]


def generate() -> str:
    # Nothing connects to the database here, so the passwords do not matter
    app = create_app(Settings(postgres_password="x", source_ro_password="x", _env_file=None))
    lines = ["// Made by backend/api/typescript.py. Do not edit. To update: npm run types", ""]
    for name, schema in sorted(app.openapi()["components"]["schemas"].items()):
        required = schema.get("required", [])
        lines.append(f"export interface {name} {{")
        lines += [f"  {field}{'' if field in required else '?'}: {as_type(kind)}" for field, kind in schema["properties"].items()]
        lines += ["}", ""]
    return "\n".join(lines)


if __name__ == "__main__":
    FILE.write_text(generate(), encoding="utf-8", newline="\n")
    print(f"wrote {FILE}")
