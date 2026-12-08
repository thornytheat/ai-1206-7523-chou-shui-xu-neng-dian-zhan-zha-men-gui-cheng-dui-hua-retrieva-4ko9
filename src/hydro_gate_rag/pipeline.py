"""End-to-end orchestrator wiring the 8 hydropower RAG subsystems into a strict DAG pipeline."""

from __future__ import annotations

import json
import os
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from .gate_rev_resolver import GateRevResolverService
from .drill_checklist_arbiter import DrillChecklistArbiterService, DrillChecklist
from .hoist_cite_ledger import HoistCiteLedgerService
from .hoist_dialog_lexer import DialogTurn, HoistDialogLexerService
from .hydro_ground_check import GroundingPolicy, HydroGroundCheckService
from .hydro_rag_eval import EvalQueryCase, HydroRagEvalService
from .plant_acl_pruner import OperatorPrincipal, PlantAclPrunerService
from .pumped_edition_vault import PumpedEditionVaultService
from .sluice_clause_fuser import RetrievalChannelConfig, SluiceClauseFuserService
from .vault_wal_db import HydroWalDatabase


def project_root_dir() -> Path:
    return Path(__file__).resolve().parent.parent.parent


def load_json_file(path: str | Path) -> dict[str, Any]:
    with open(path, "r", encoding="utf-8-sig") as handle:
        return json.load(handle)


@dataclass(frozen=True)
class PipelineResult:
    trace_id: str
    operator_id: str
    as_of_utc: str
    config_hash: str
    epoch_seq: int
    lexed: dict[str, Any]
    acl_prune: dict[str, Any]
    revision_resolution: dict[str, Any]
    retrieval: dict[str, Any]
    grounding: dict[str, Any]
    ledger_entry: dict[str, Any]
    acl_leak_detected: bool
    obsolete_leak_detected: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "trace_id": self.trace_id,
            "operator_id": self.operator_id,
            "as_of_utc": self.as_of_utc,
            "config_hash": self.config_hash,
            "epoch_seq": self.epoch_seq,
            "acl_leak_detected": self.acl_leak_detected,
            "obsolete_leak_detected": self.obsolete_leak_detected,
            "lexed": self.lexed,
            "acl_prune": self.acl_prune,
            "revision_resolution": self.revision_resolution,
            "retrieval": self.retrieval,
            "grounding": self.grounding,
            "ledger_entry": self.ledger_entry,
        }


class HydroGatePipeline:
    """Coordinates dialog lexing, pre-retrieval ACL pruning, DAG revision resolution, RRF fusion, grounding, and audit logging."""

    def __init__(
        self,
        *,
        db_path: str | Path | None = None,
        acl_config_path: str | Path | None = None,
        directives_seed_path: str | Path | None = None,
        fallback_dir: str | Path | None = None,
    ) -> None:
        root = project_root_dir()
        resolved_db = db_path or os.environ.get("HYDRO_RAG_DB_PATH") or "/tmp/hydro_gate_rag.sqlite3"
        resolved_acl = Path(acl_config_path or os.environ.get("HYDRO_RAG_ACL_CONFIG") or root / "configs/hydro_acl_policy.json")
        resolved_seed = Path(directives_seed_path or os.environ.get("HYDRO_RAG_DIRECTIVES_SEED") or root / "configs/gate_directives_seed.json")

        self.acl_policy_data = load_json_file(resolved_acl)
        self.seed_data = load_json_file(resolved_seed)
        self.principals: dict[str, OperatorPrincipal] = {
            op_id: OperatorPrincipal.from_dict(op_cfg)
            for op_id, op_cfg in self.acl_policy_data.get("operators", {}).items()
        }

        self.wal_db = HydroWalDatabase(resolved_db, fallback_dir=fallback_dir)
        self.lexer = HoistDialogLexerService()
        self.acl_pruner = PlantAclPrunerService(
            clearance_ranks=self.acl_policy_data.get("clearance_hierarchy")
        )
        self.rev_resolver = GateRevResolverService()
        self.fuser = SluiceClauseFuserService(RetrievalChannelConfig())
        self.ground_checker = HydroGroundCheckService(GroundingPolicy())
        self.cite_ledger = HoistCiteLedgerService(wal_db=self.wal_db)
        self.edition_vault = PumpedEditionVaultService(
            wal_db=self.wal_db,
            acl_pruner=self.acl_pruner,
            rev_resolver=self.rev_resolver,
            cite_ledger=self.cite_ledger,
        )
        self.eval_service = HydroRagEvalService()
        self.drill_arbiter = DrillChecklistArbiterService(
            acl_pruner=self.acl_pruner,
            rev_resolver=self.rev_resolver,
            ground_checker=self.ground_checker,
            clearance_ranks=self.acl_policy_data.get("clearance_hierarchy"),
        )

        self.edition_vault.seed_initial_directives(
            list(self.seed_data.get("directives", [])),
            actor_id="pipeline_init",
        )

    def get_principal(self, operator_id: str) -> OperatorPrincipal:
        if operator_id not in self.principals:
            raise KeyError(f"Unknown operator_id: {operator_id}")
        return self.principals[operator_id]

    def ask(
        self,
        *,
        operator_id: str,
        query_utterance: str,
        history: Iterable[dict[str, Any] | DialogTurn] = (),
        as_of_utc: str = "2026-06-15T06:00:00Z",
        scope_to_anchors: bool = False,
        draft_sentences: list[tuple[str, str | None]] | None = None,
        trace_id: str | None = None,
    ) -> PipelineResult:
        principal = self.get_principal(operator_id)
        snapshot = self.edition_vault.get_snapshot()
        config_hash = snapshot.config_hash

        turn_objs = [
            t if isinstance(t, DialogTurn) else DialogTurn(
                turn_id=int(t.get("turn_id", idx)),
                role=str(t.get("role", "operator")),
                utterance=str(t.get("utterance", "")),
            )
            for idx, t in enumerate(history, start=1)
        ]
        lexed = self.lexer.lex_dialog(query_utterance, history=turn_objs)

        zone_filter = lexed.resolved_anchors.powerhouse_zone if scope_to_anchors else None
        unit_filter = lexed.resolved_anchors.unit_id

        # Pre-retrieval ACL pruning BEFORE revision indexing or retrieval scoring
        acl_result = self.acl_pruner.prune_corpus(
            principal,
            snapshot.directives,
            config_hash=config_hash,
            target_zone_filter=zone_filter,
            target_unit_filter=unit_filter,
        )

        # Revision DAG resolution & half-open UTC window validation on authorized records ONLY
        rev_result = self.rev_resolver.resolve_revisions(
            acl_result.authorized_records,
            as_of_utc=as_of_utc,
            config_hash=config_hash,
        )

        # Hybrid sparse + dense RRF retrieval over authorized & active clauses ONLY
        retrieval_result = self.fuser.retrieve(
            lexed.rewritten_query,
            rev_result.active_records,
        )

        blocked_or_denied = set(acl_result.denied_ids) | set(rev_result.blocked_ids)
        cand_dicts = [
            {
                "directive_id": c.directive_id,
                "edition_no": c.edition_no,
                "powerhouse_zone": c.powerhouse_zone,
                "unit_id": c.unit_id,
                "clause_title": c.clause_title,
                "clause_body": c.clause_body,
                "sparse_raw_score": c.sparse_raw_score,
                "dense_raw_score": c.dense_raw_score,
                "rrf_score": c.rrf_score,
                "matched_terms": c.matched_terms,
            }
            for c in retrieval_result.candidates
        ]

        grounding_result = self.ground_checker.verify_and_assemble(
            query_text=lexed.rewritten_query,
            query_terms=retrieval_result.query_terms,
            candidates=cand_dicts,
            blocked_or_denied_ids=blocked_or_denied,
            draft_sentences=draft_sentences,
        )

        retrieved_ids = [c.directive_id for c in retrieval_result.candidates]
        cited_ids = list(grounding_result.cited_directive_ids)
        acl_leak = bool(self.acl_pruner.verify_no_leak(retrieved_ids + cited_ids, acl_result))
        obsolete_leak = any(did in rev_result.blocked_ids for did in retrieved_ids + cited_ids)

        resolved_trace = trace_id or f"tr-{uuid.uuid4().hex[:12]}"
        primary_zone = (
            lexed.resolved_anchors.powerhouse_zone
            or (sorted(principal.allowed_zones)[0] if principal.allowed_zones else "UNSPECIFIED")
        )
        ledger_entry = self.cite_ledger.record_decision(
            trace_id=resolved_trace,
            operator_id=operator_id,
            powerhouse_zone=primary_zone,
            query_text=lexed.rewritten_query,
            decision_status=grounding_result.decision_status,
            cited_directives=cited_ids,
            blocked_directives=sorted(blocked_or_denied),
            config_hash=config_hash,
        )

        return PipelineResult(
            trace_id=resolved_trace,
            operator_id=operator_id,
            as_of_utc=as_of_utc,
            config_hash=config_hash,
            epoch_seq=snapshot.epoch_seq,
            lexed=lexed.to_dict(),
            acl_prune=acl_result.to_dict(),
            revision_resolution=rev_result.to_dict(),
            retrieval=retrieval_result.to_dict(),
            grounding=grounding_result.to_dict(),
            ledger_entry=ledger_entry.to_dict(),
            acl_leak_detected=acl_leak,
            obsolete_leak_detected=obsolete_leak,
        )

    def adjudicate_drill_checklist(
        self,
        *,
        checklist: dict[str, Any] | DrillChecklist,
        operator_id: str | None = None,
        principal: OperatorPrincipal | None = None,
        as_of_utc: str | int | None = None,
        trace_id: str | None = None,
        record_ledger: bool = True,
        directives: list[dict[str, Any]] | None = None,
    ):
        """Adjudicate a 演练核对单 at its dispatch instant with per-item delivery rulings.

        Uses the current WAL vault snapshot (including concurrent releases that became
        effective before dispatch) unless an explicit ``directives`` corpus is supplied.
        The returned result's ``to_dict()`` is the clearance-safe delivery view;
        ``to_audit_dict()`` carries the privileged successor chain.
        """
        if principal is None:
            if not operator_id:
                raise ValueError("operator_id or principal must be provided for drill adjudication")
            principal = self.get_principal(operator_id)

        if directives is None:
            snapshot = self.edition_vault.get_snapshot()
            corpus = list(snapshot.directives)
            config_hash = snapshot.config_hash
            epoch_seq = snapshot.epoch_seq
        else:
            corpus = list(directives)
            config_hash = ""
            epoch_seq = 0

        return self.drill_arbiter.adjudicate(
            checklist=checklist,
            principal=principal,
            directives=corpus,
            as_of_utc=as_of_utc,
            config_hash=config_hash,
            epoch_seq=epoch_seq,
            trace_id=trace_id,
            cite_ledger=self.cite_ledger if record_ledger else None,
            record_ledger=record_ledger,
        )

    # Short-verb alias used by checklist-oriented callers.
    adjudicate_checklist = adjudicate_drill_checklist

    def evaluate_dataset(self, dataset_path: str | Path) -> dict[str, Any]:
        payload = load_json_file(dataset_path)
        k = int(payload.get("k", 3))
        main_cases = [EvalQueryCase.from_dict(c) for c in payload.get("cases", [])]
        neg_cases = [EvalQueryCase.from_dict(c) for c in payload.get("all_negative_cases", [])]
        main_report = self.eval_service.evaluate_suite(main_cases, k=k)
        neg_report = self.eval_service.evaluate_suite(neg_cases, k=k)
        return {
            "benchmark_name": payload.get("benchmark_name", "custom"),
            "main_suite": main_report.to_dict(),
            "all_negative_suite": neg_report.to_dict(),
        }
