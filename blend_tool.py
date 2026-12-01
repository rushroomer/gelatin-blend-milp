"""JSON tool adapter for a trusted local inventory and saved MILP report."""

import argparse
import json
from pathlib import Path

from src.agent_tools import execute_tool, tool_definitions
from src.data_loader import compute_inventory_snapshot_hash
from src.inventory_balance import read_inventory


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("definitions")
    snap = sub.add_parser("snapshot")
    snap.add_argument("inventory", type=Path)
    call = sub.add_parser("call")
    call.add_argument("inventory", type=Path)
    call.add_argument("request", type=Path)
    call.add_argument("output", type=Path)
    call.add_argument(
        "--saved-report",
        type=Path,
        help="Previously persisted trusted solve response for selection",
    )
    args = parser.parse_args()
    if args.command == "definitions":
        print(json.dumps(tool_definitions(), ensure_ascii=False, indent=2))
        return
    pool = read_inventory(args.inventory.read_bytes(), args.inventory.name)
    if args.command == "snapshot":
        print(compute_inventory_snapshot_hash(pool))
        return
    request = json.loads(args.request.read_text(encoding="utf-8-sig"))
    report = (
        json.loads(args.saved_report.read_text(encoding="utf-8-sig"))
        if args.saved_report
        else None
    )
    response = execute_tool(request, pool, report=report)
    args.output.write_text(
        json.dumps(response, ensure_ascii=False, allow_nan=False, indent=2),
        encoding="utf8",
    )
    if "error" in response:
        raise SystemExit(2)


if __name__ == "__main__":
    main()
