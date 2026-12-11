"""Utilities for parsing Markdown runbooks."""

from pathlib import Path


def parse_runbook_file(path: Path) -> dict:
    text = path.read_text(encoding="utf-8")
    meta: dict[str, str] = {}
    body = text

    if text.startswith("---"):
        parts = text.split("---", 2)
        if len(parts) == 3:
            for line in parts[1].strip().splitlines():
                if ":" in line:
                    key, value = line.split(":", 1)
                    meta[key.strip()] = value.strip()
            body = parts[2].strip()

    title = next(
        (
            line.lstrip("# ").strip()
            for line in body.splitlines()
            if line.startswith("#")
        ),
        path.stem,
    )

    return {
        "runbook_id": meta.get("runbook_id", path.stem.upper()),
        "service": meta.get("service", "general"),
        "severity": meta.get("severity", "P2"),
        "title": title,
        "content": body,
    }