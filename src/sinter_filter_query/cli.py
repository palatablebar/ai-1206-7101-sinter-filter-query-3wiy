"""Command-line interface for sinter_filter_query."""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

from sinter_filter_query.rewrite_coordinator import RewriteCoordinator


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sinter_filter_query",
        description="Sintered metal filter micron-mesh query rewrite and corrosion dictionary CLI",
    )
    parser.add_argument(
        "--db",
        default=None,
        help="Optional SQLite WAL database path (defaults to temp file for demo/eval or env SINTER_DB_PATH)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("demo", help="Run full sample_data rewrite, publish, audit, and eval demonstration")
    sub.add_parser("degraded", help="Run degraded storage, extreme logits, overlap, and OOD demonstration")

    p_rw = sub.add_parser("rewrite", help="Rewrite and calibrate a single filter query")
    p_rw.add_argument("--query", required=True, help="Raw industrial filter query string")
    p_rw.add_argument("--time-utc", default=None, help="Optional UTC ISO-8601 evaluation timestamp")
    p_rw.add_argument("--beam-width", type=int, default=5, help="Beam width for DAG expansion")
    p_rw.add_argument("--strict-cycle", action="store_true", help="Fail if alias graph has a cycle")

    p_ed = sub.add_parser("edition", help="Inspect, publish, or roll back dictionary editions")
    ed_sub = p_ed.add_subparsers(dest="edition_action", required=True)
    ed_sub.add_parser("state", help="Show active dictionary edition and cache state")

    p_pub = ed_sub.add_parser("publish", help="Publish a new dictionary edition with optimistic lock")
    p_pub.add_argument("--expected-version", type=int, required=True)
    p_pub.add_argument("--tag", required=True)
    p_pub.add_argument("--payload-file", required=True, help="JSON file containing dictionary payload")
    p_pub.add_argument("--canary-pct", type=int, default=100)
    p_pub.add_argument("--author", default="cli-operator")

    p_rb = ed_sub.add_parser("rollback", help="Roll back to a prior edition version")
    p_rb.add_argument("--expected-version", type=int, required=True)
    p_rb.add_argument("--target-version", type=int, required=True)
    p_rb.add_argument("--author", default="cli-operator")

    p_ev = sub.add_parser("eval", help="Run offline retrieval probe over mixed evaluation cases")
    p_ev.add_argument("--input", default=None, help="Path to JSON evaluation cases file")
    p_ev.add_argument("--k", nargs="+", type=int, default=[1, 3, 5], help="Cutoff values for NDCG@k/Recall@k")

    p_so = sub.add_parser("sourcing", help="Open/confirm/inspect inquiry-driven sourcing selection cases")
    so_sub = p_so.add_subparsers(dest="sourcing_action", required=True)

    p_open = so_sub.add_parser("open", help="Open an inquiry case and get reason-backed SKU dispositions")
    p_open.add_argument("--case-id", required=True)
    p_open.add_argument("--inquiry", required=True, help="Raw inquiry text; claims are auto-extracted")
    p_open.add_argument("--cap-um", default=None, help="Optional hard absolute pore-size upper limit in microns")
    p_open.add_argument("--alloy", action="append", default=None, help="Repeatable alloy scope filter")
    p_open.add_argument("--claims-file", default=None, help="Optional explicit claims JSON file")

    p_conf = so_sub.add_parser("confirm", help="Append a customer-confirmed precision revision")
    p_conf.add_argument("--case-id", required=True)
    p_conf.add_argument("--kind", required=True, choices=["micron", "mesh"])
    p_conf.add_argument("--value", required=True, type=float)
    p_conf.add_argument("--cap-um", default=None)

    p_get = so_sub.add_parser("get", help="Inspect one revision (default latest) or all revisions of a case")
    p_get.add_argument("--case-id", required=True)
    p_get.add_argument("--revision", type=int, default=None)
    p_get.add_argument("--all-revisions", action="store_true")

    return parser


def _run_sourcing(coord: RewriteCoordinator, args: argparse.Namespace) -> dict[str, Any]:
    action = args.sourcing_action
    if action == "open":
        claims = None
        if args.claims_file:
            loaded = json.loads(Path(args.claims_file).read_text(encoding="utf-8"))
            claims = loaded.get("claims", loaded) if isinstance(loaded, dict) else loaded
        cap = float(args.cap_um) if args.cap_um is not None else None
        return coord.open_sourcing_case(
            case_id=args.case_id,
            raw_inquiry=args.inquiry,
            claims=claims,
            alloy_scope=args.alloy,
            absolute_pore_cap_um=cap,
        )
    if action == "confirm":
        cap = float(args.cap_um) if args.cap_um is not None else None
        return coord.confirm_sourcing_case(
            case_id=args.case_id,
            confirmed_kind=args.kind,
            confirmed_value=args.value,
            absolute_pore_cap_um=cap,
        )
    if action == "get":
        if args.all_revisions:
            return coord.list_sourcing_revisions(args.case_id)
        return coord.get_sourcing_case(args.case_id, args.revision)
    raise ValueError(f"Unknown sourcing action: {action}")


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    tmp_ctx: tempfile.TemporaryDirectory[str] | None = None
    db_path = args.db
    if db_path is None and args.command in {"demo", "degraded", "eval"}:
        tmp_ctx = tempfile.TemporaryDirectory()
        db_path = str(Path(tmp_ctx.name) / "cli_run.sqlite")

    try:
        coord = RewriteCoordinator(db_path=db_path)
        result: dict[str, Any]

        if args.command == "demo":
            result = coord.run_demo()
        elif args.command == "degraded":
            result = coord.run_degraded_demo()
        elif args.command == "rewrite":
            result = coord.process_query(
                raw_query=args.query,
                eval_time_utc=args.time_utc,
                beam_width=args.beam_width,
                strict_cycle=args.strict_cycle,
            )
        elif args.command == "edition":
            if args.edition_action == "state":
                result = coord.dict_vault.get_state()
            elif args.edition_action == "publish":
                payload = json.loads(Path(args.payload_file).read_text(encoding="utf-8"))
                result = coord.publish_edition(
                    expected_version=args.expected_version,
                    edition_tag=args.tag,
                    payload=payload,
                    author=args.author,
                    canary_pct=args.canary_pct,
                )
            elif args.edition_action == "rollback":
                result = coord.rollback_edition(
                    expected_version=args.expected_version,
                    target_version=args.target_version,
                    author=args.author,
                )
            else:
                parser.error(f"Unknown edition action: {args.edition_action}")
                return 2
        elif args.command == "eval":
            raw_cases = None
            if args.input:
                raw_cases = json.loads(Path(args.input).read_text(encoding="utf-8"))
            result = coord.run_eval_probe(raw_cases=raw_cases, k_values=args.k)
        elif args.command == "sourcing":
            result = _run_sourcing(coord, args)
        else:
            parser.error(f"Unknown command: {args.command}")
            return 2

        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 0
    except Exception as exc:
        err_payload = {
            "error": str(exc),
            "code": getattr(exc, "error_code", type(exc).__name__),
        }
        print(json.dumps(err_payload, ensure_ascii=False, indent=2), file=sys.stderr)
        return 1
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()


if __name__ == "__main__":
    sys.exit(main())
