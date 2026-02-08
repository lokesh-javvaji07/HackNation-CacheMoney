from __future__ import annotations

import argparse
import json
from pathlib import Path

from supportmind.dataset_loader import WorkbookLoader


def main() -> None:
    parser = argparse.ArgumentParser(description="Export workbook sheets into JSON files")
    parser.add_argument("--dataset", required=True, help="Path to workbook (.xlsx)")
    parser.add_argument(
        "--out-dir",
        default="data_exports",
        help="Directory where JSON exports are written",
    )
    args = parser.parse_args()

    loader = WorkbookLoader(args.dataset)
    dataset = loader.load()

    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    manifest: dict[str, int] = {}
    for sheet_name, rows in dataset.tables.items():
        safe_name = sheet_name.lower().replace(" ", "_")
        target = out_dir / f"{safe_name}.json"
        target.write_text(json.dumps(rows, ensure_ascii=True, indent=2), encoding="utf-8")
        manifest[sheet_name] = len(rows)

    (out_dir / "manifest.json").write_text(
        json.dumps({"dataset": args.dataset, "counts": manifest}, ensure_ascii=True, indent=2),
        encoding="utf-8",
    )

    print(f"Exported {len(manifest)} sheets to {out_dir}")


if __name__ == "__main__":
    main()
