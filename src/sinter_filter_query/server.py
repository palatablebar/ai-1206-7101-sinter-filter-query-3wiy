"""Standard-library ThreadingHTTPServer JSON API for sinter_filter_query."""

from __future__ import annotations

import argparse
import json
import os
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

from sinter_filter_query.alloy_alias_dag import AliasCycleError
from sinter_filter_query.chloride_gate import InvalidPolicyWindowError, PolicyWindowConflictError
from sinter_filter_query.media_dict_vault import StaleVersionError
from sinter_filter_query.rewrite_coordinator import RewriteCoordinator
from sinter_filter_query.sourcing_selection import CaseAlreadyConfirmedError, CaseNotFoundError

ROUTE_MANIFEST: tuple[dict[str, str], ...] = (
    {"method": "GET", "path": "/healthz", "summary": "Service health and active edition check"},
    {"method": "GET", "path": "/routes", "summary": "List available JSON HTTP API routes"},
    {"method": "POST", "path": "/api/sinter/rewrite", "summary": "Clean, rewrite, gate, calibrate, and audit query"},
    {"method": "POST", "path": "/api/sinter/normalize", "summary": "Normalize micron/mesh units and extract specs"},
    {"method": "POST", "path": "/api/chloride/check", "summary": "Evaluate corrosion policy and UTC half-open windows"},
    {"method": "GET", "path": "/api/editions/state", "summary": "Get active dictionary edition and cache state"},
    {"method": "POST", "path": "/api/editions/publish", "summary": "Publish dictionary edition with optimistic lock"},
    {"method": "POST", "path": "/api/editions/rollback", "summary": "Roll back dictionary edition with optimistic lock"},
    {"method": "POST", "path": "/api/eval/probe", "summary": "Run offline MRR/NDCG/Recall evaluation probe"},
    {"method": "GET", "path": "/api/audit/chain", "summary": "Inspect and verify SHA-256 audit hash chain"},
    {"method": "POST", "path": "/api/sourcing/cases", "summary": "Open inquiry case with conflict-aware SKU dispositions"},
    {"method": "POST", "path": "/api/sourcing/cases/confirm", "summary": "Append confirmed-precision revision and reselect"},
    {"method": "GET", "path": "/api/sourcing/cases", "summary": "Get sourcing case revision(s) with original dispositions"},
)


class RequestValidationError(ValueError):
    """Raised on malformed JSON bodies or missing/invalid request fields."""


class SinterHttpHandler(BaseHTTPRequestHandler):
    """HTTP JSON request handler wired to a shared RewriteCoordinator instance."""

    coordinator: RewriteCoordinator

    def log_message(self, format: str, *args: Any) -> None:
        return

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        body = (json.dumps(payload, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self) -> dict[str, Any]:
        raw_len = self.headers.get("Content-Length")
        if raw_len is None:
            raise RequestValidationError("Missing Content-Length header")
        try:
            length = int(raw_len)
        except ValueError as exc:
            raise RequestValidationError("Invalid Content-Length header") from exc
        if length <= 0 or length > 2 * 1024 * 1024:
            raise RequestValidationError("Request body must be non-empty and <= 2MB")
        raw = self.rfile.read(length)
        try:
            parsed = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RequestValidationError(f"Malformed JSON body: {exc}") from exc
        if not isinstance(parsed, dict):
            raise RequestValidationError("JSON body must be an object")
        return parsed

    @staticmethod
    def _require_str(body: dict[str, Any], field: str) -> str:
        val = body.get(field)
        if not isinstance(val, str) or not val.strip():
            raise RequestValidationError(f"Missing or invalid non-empty string field '{field}'")
        return val

    @staticmethod
    def _require_int(body: dict[str, Any], field: str) -> int:
        val = body.get(field)
        if isinstance(val, bool) or not isinstance(val, int):
            raise RequestValidationError(f"Missing or invalid integer field '{field}'")
        return val

    def do_GET(self) -> None:
        path, _, query_string = self.path.partition("?")
        try:
            if path == "/healthz":
                state = self.coordinator.dict_vault.get_state()
                self._send_json(
                    HTTPStatus.OK,
                    {
                        "status": "ok",
                        "active_version": state["active_version"],
                        "config_hash": state["config_hash"],
                        "storage_mode": state["vault"]["storage_mode"],
                    },
                )
                return
            if path == "/routes":
                self._send_json(HTTPStatus.OK, {"routes": list(ROUTE_MANIFEST)})
                return
            if path == "/api/editions/state":
                self._send_json(HTTPStatus.OK, self.coordinator.dict_vault.get_state())
                return
            if path == "/api/audit/chain":
                self._send_json(HTTPStatus.OK, self.coordinator.get_audit_chain())
                return
            if path == "/api/sourcing/cases":
                params = urllib.parse.parse_qs(query_string)
                if "case_id" not in params or not params["case_id"][0].strip():
                    raise RequestValidationError("Missing required query parameter 'case_id'")
                case_id = params["case_id"][0]
                revision: int | None = None
                if "revision" in params:
                    try:
                        revision = int(params["revision"][0])
                    except ValueError as exc:
                        raise RequestValidationError("Query parameter 'revision' must be an integer") from exc
                if "all_revisions" in params and params["all_revisions"][0] in {"1", "true", "True"}:
                    self._send_json(HTTPStatus.OK, self.coordinator.list_sourcing_revisions(case_id))
                else:
                    self._send_json(HTTPStatus.OK, self.coordinator.get_sourcing_case(case_id, revision))
                return
            self._send_json(
                HTTPStatus.NOT_FOUND,
                {"error": f"Unknown route: {path}", "code": "NOT_FOUND"},
            )
        except RequestValidationError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc), "code": "INVALID_REQUEST"})
        except CaseNotFoundError as exc:
            self._send_json(
                HTTPStatus.NOT_FOUND,
                {"error": str(exc), "code": "SOURCING_CASE_NOT_FOUND"},
            )
        except Exception as exc:
            self._send_json(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                {"error": str(exc), "code": "INTERNAL_ERROR"},
            )

    def do_POST(self) -> None:
        path = self.path.split("?", 1)[0]
        try:
            if path not in {r["path"] for r in ROUTE_MANIFEST if r["method"] == "POST"}:
                self._send_json(
                    HTTPStatus.NOT_FOUND,
                    {"error": f"Unknown route: {path}", "code": "NOT_FOUND"},
                )
                return
            body = self._read_json_body()

            if path == "/api/sinter/rewrite":
                query = self._require_str(body, "query")
                res = self.coordinator.process_query(
                    raw_query=query,
                    eval_time_utc=body.get("eval_time_utc"),
                    beam_width=body.get("beam_width"),
                    strict_cycle=body.get("strict_cycle"),
                )
                self._send_json(HTTPStatus.OK, res)
                return

            if path == "/api/sinter/normalize":
                query = self._require_str(body, "query")
                self._send_json(HTTPStatus.OK, self.coordinator.normalize_query(query))
                return

            if path == "/api/chloride/check":
                alloys = body.get("candidate_alloys")
                if alloys is None and isinstance(body.get("alloy"), str):
                    alloys = [body["alloy"]]
                if not isinstance(alloys, list) or not all(isinstance(a, str) for a in alloys):
                    raise RequestValidationError("Missing 'candidate_alloys' list or 'alloy' string")
                res = self.coordinator.check_chloride(
                    candidate_alloys=alloys,
                    chloride_ppm=body.get("chloride_ppm"),
                    temp_c=body.get("temp_c"),
                    ph=body.get("ph"),
                    eval_time_utc=body.get("eval_time_utc"),
                    strict_overlap=bool(body.get("strict_overlap", False)),
                    override_rules=body.get("rules"),
                )
                self._send_json(HTTPStatus.OK, res)
                return

            if path == "/api/editions/publish":
                expected_ver = self._require_int(body, "expected_version")
                edition_tag = self._require_str(body, "edition_tag")
                payload = body.get("payload")
                if not isinstance(payload, dict):
                    raise RequestValidationError("Missing or invalid dict field 'payload'")
                canary_pct = body.get("canary_pct", 100)
                if isinstance(canary_pct, bool) or not isinstance(canary_pct, int):
                    raise RequestValidationError("Field 'canary_pct' must be an integer")
                author = str(body.get("author", "api-operator"))
                res = self.coordinator.publish_edition(
                    expected_version=expected_ver,
                    edition_tag=edition_tag,
                    payload=payload,
                    author=author,
                    canary_pct=canary_pct,
                )
                self._send_json(HTTPStatus.OK, res)
                return

            if path == "/api/editions/rollback":
                expected_ver = self._require_int(body, "expected_version")
                target_ver = self._require_int(body, "target_version")
                author = str(body.get("author", "api-operator"))
                res = self.coordinator.rollback_edition(
                    expected_version=expected_ver,
                    target_version=target_ver,
                    author=author,
                )
                self._send_json(HTTPStatus.OK, res)
                return

            if path == "/api/eval/probe":
                cases = body.get("cases")
                if cases is not None and not isinstance(cases, list):
                    raise RequestValidationError("Field 'cases' must be a list of case objects")
                k_values = body.get("k_values")
                if k_values is not None and (
                    not isinstance(k_values, list) or not all(isinstance(k, int) for k in k_values)
                ):
                    raise RequestValidationError("Field 'k_values' must be a list of integers")
                self._send_json(
                    HTTPStatus.OK,
                    self.coordinator.run_eval_probe(raw_cases=cases, k_values=k_values),
                )
                return

            if path == "/api/sourcing/cases":
                case_id = self._require_str(body, "case_id")
                raw_inquiry = self._require_str(body, "raw_inquiry")
                claims = body.get("claims")
                if claims is not None and not isinstance(claims, list):
                    raise RequestValidationError("Field 'claims' must be a list of claim objects")
                alloy_scope = body.get("alloy_scope")
                if alloy_scope is not None and (
                    not isinstance(alloy_scope, list) or not all(isinstance(a, str) for a in alloy_scope)
                ):
                    raise RequestValidationError("Field 'alloy_scope' must be a list of strings")
                self._send_json(
                    HTTPStatus.OK,
                    self.coordinator.open_sourcing_case(
                        case_id=case_id,
                        raw_inquiry=raw_inquiry,
                        claims=claims,
                        media_form=body.get("media_form"),
                        alloy_scope=alloy_scope,
                        absolute_pore_cap_um=body.get("absolute_pore_cap_um"),
                        created_at_utc=body.get("created_at_utc"),
                    ),
                )
                return

            if path == "/api/sourcing/cases/confirm":
                case_id = self._require_str(body, "case_id")
                confirmed_kind = self._require_str(body, "confirmed_kind")
                confirmed_value = body.get("confirmed_value")
                if isinstance(confirmed_value, bool) or not isinstance(confirmed_value, (int, float)):
                    raise RequestValidationError("Field 'confirmed_value' must be a number")
                self._send_json(
                    HTTPStatus.OK,
                    self.coordinator.confirm_sourcing_case(
                        case_id=case_id,
                        confirmed_kind=confirmed_kind,
                        confirmed_value=float(confirmed_value),
                        absolute_pore_cap_um=body.get("absolute_pore_cap_um"),
                        created_at_utc=body.get("created_at_utc"),
                    ),
                )
                return

        except RequestValidationError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc), "code": "INVALID_REQUEST"})
        except StaleVersionError as exc:
            self._send_json(
                HTTPStatus.CONFLICT,
                {
                    "error": str(exc),
                    "code": exc.error_code,
                    "expected_version": exc.expected_version,
                    "actual_version": exc.actual_version,
                },
            )
        except CaseNotFoundError as exc:
            self._send_json(
                HTTPStatus.NOT_FOUND,
                {"error": str(exc), "code": "SOURCING_CASE_NOT_FOUND"},
            )
        except CaseAlreadyConfirmedError as exc:
            self._send_json(
                HTTPStatus.CONFLICT,
                {"error": str(exc), "code": "SOURCING_CASE_ALREADY_CONFIRMED"},
            )
        except (AliasCycleError, InvalidPolicyWindowError, PolicyWindowConflictError, ValueError, KeyError) as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc), "code": "INVALID_REQUEST"})
        except Exception as exc:
            self._send_json(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                {"error": str(exc), "code": "INTERNAL_ERROR"},
            )


def create_server(
    host: str = "0.0.0.0",
    port: int = 8000,
    coordinator: RewriteCoordinator | None = None,
) -> ThreadingHTTPServer:
    """Create a configured ThreadingHTTPServer bound to host:port."""
    coord = coordinator or RewriteCoordinator()

    class BoundHandler(SinterHttpHandler):
        pass

    BoundHandler.coordinator = coord
    return ThreadingHTTPServer((host, port), BoundHandler)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Start sinter_filter_query HTTP API server")
    parser.add_argument("--host", default=os.environ.get("SINTER_HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("SINTER_PORT", "8000")))
    parser.add_argument("--db", default=os.environ.get("SINTER_DB_PATH"))
    args = parser.parse_args(argv)

    coord = RewriteCoordinator(db_path=args.db)
    server = create_server(host=args.host, port=args.port, coordinator=coord)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
