"""Load Markdown runbooks into the local Milvus Lite database."""

from pathlib import Path
from incidentops.rag.milvus_store import RunbookStore


def parse_runbook_file(path: Path) -> dict:
    text = path.read_text(encoding="utf-8")
    meta: dict[str, str] = {}
    body = text

    if text.startswith("---"):
        parts = text.split("---", 2)
        if len(parts) == 3:
            for line in parts[1].strip().splitlines():
                if ":" in line:
                    k, v = line.split(":", 1)
                    meta[k.strip()] = v.strip()
            body = parts[2].strip()

    title = next((line.lstrip("# ").strip() for line in body.splitlines() if line.startswith("#")), path.stem)
    return {
        "runbook_id": meta.get("runbook_id", path.stem.upper()),
        "service": meta.get("service", "general"),
        "severity": meta.get("severity", "P2"),
        "title": title,
        "content": body,
    }


def main() -> None:
    runbook_dir = Path("runbooks")
    files = sorted(runbook_dir.glob("*.md"))
    records = [parse_runbook_file(f) for f in files]
    store = RunbookStore()
    count = store.upsert_runbooks(records)
    print(f"Seeded {count} runbook(s) into Milvus at {store.db_path}")


if __name__ == "__main__":
    main()