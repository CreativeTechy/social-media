"""python -m migration_tool {dry-run|apply|resume|reconcile} ... (see docs/migration.md)"""
from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from . import Interrupted, Migration, MigrationError, load_resolutions
from .reconcile import reconcile


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="migration_tool", description=__doc__)
    p.add_argument("mode", choices=["dry-run", "apply", "resume", "reconcile"])
    p.add_argument("--target-url", default=os.environ.get("MIGRATION_TARGET_URL") or os.environ.get("DATABASE_URL"),
                   help="isolated unified database (default: $MIGRATION_TARGET_URL, then $DATABASE_URL)")
    p.add_argument("--da-url", default=os.environ.get("MIGRATION_DA_URL"), help="restored data-analysis backup (opened read-only)")
    p.add_argument("--sc-url", default=os.environ.get("MIGRATION_SC_URL"), help="restored strata-scraper backup (opened read-only)")
    p.add_argument("--da-storage", type=Path, help="copy of data-analysis storage/ (document files)")
    p.add_argument("--sc-verify-storage", type=Path, help="copy of strata-scraper's Under Scope media directory")
    p.add_argument("--target-storage", type=Path, help="unified storage/ directory to copy document files into")
    p.add_argument("--verify-storage", type=Path, help="unified VERIFY_STORAGE_DIR to copy media into")
    p.add_argument("--resolutions", type=Path, help="JSON file with explicit user/project/role resolutions")
    p.add_argument("--report", type=Path, help="write the JSON result here")
    p.add_argument("--stop-after", help="apply only: interrupt after this step finished (rehearses an interruption)")
    p.add_argument("--keep-sessions", action="store_true", help="apply only: do not clear target sessions at the end")
    args = p.parse_args(argv)
    if not args.target_url:
        p.error("--target-url (or DATABASE_URL) is required")
    try:
        if args.mode == "reconcile":
            result = reconcile(args.target_url, args.da_url, args.sc_url, target_storage=args.target_storage)
            for c in result["checks"]:
                detail = "" if c["ok"] or not c["detail"] else " " + json.dumps(c["detail"], default=str)[:300]
                print(("PASS " if c["ok"] else "FAIL ") + c["check"] + detail)
            print(f"unresolved rows: {len(result['unresolved'])}; documented merges: {len(result['merges'])}")
            code = 0 if result["ok"] else 2
        else:
            m = Migration(target_url=args.target_url, da_url=args.da_url, sc_url=args.sc_url, da_storage=args.da_storage,
                          sc_verify_storage=args.sc_verify_storage, target_storage=args.target_storage,
                          verify_storage=args.verify_storage, resolutions=load_resolutions(args.resolutions),
                          dry_run=args.mode == "dry-run", stop_after=args.stop_after, reset_sessions=not args.keep_sessions)
            try:
                result = m.run(args.mode)
            finally:
                m.close()
            for etype, c in result["entities"].items():
                print(f"{etype:34s} " + " ".join(f"{k}={v}" for k, v in sorted(c.items())))
            for u in result["unresolved"]:
                print(f"UNRESOLVED {u['source_system']}:{u['entity_type']}:{u['legacy_id']} {u['reason']} {json.dumps(u['detail'])[:160]}")
            for mg in result["merges"]:
                print(f"MERGED     {mg['source_system']}:{mg['entity_type']}:{mg['legacy_id']} -> {mg['new_id']} ({mg['note']})")
            code = 0
    except Interrupted as exc:
        print(f"interrupted after step {exc}; run `resume` to continue", file=sys.stderr)
        return 3
    except MigrationError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if args.report:
        args.report.write_text(json.dumps(result, indent=2, default=str), encoding="utf-8")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
