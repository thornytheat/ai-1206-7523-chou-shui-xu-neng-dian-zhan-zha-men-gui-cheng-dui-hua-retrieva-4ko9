"""Pre-retrieval powerhouse, unit, permit, and clearance ACL pruner with config_hash caching."""

from __future__ import annotations

import hashlib
import json
from typing import Any, Iterable

from .contracts import (
    DEFAULT_CLEARANCE_RANKS,
    AclDenyRecord,
    AclPruneResult,
    ClauseAccessSpec,
    OperatorPrincipal,
)


class PlantAclPrunerService:
    """Filters unauthorized directives BEFORE retrieval indexing or scoring."""

    def __init__(self, clearance_ranks: dict[str, int] | None = None) -> None:
        self.clearance_ranks = dict(clearance_ranks or DEFAULT_CLEARANCE_RANKS)
        self._cache: dict[tuple[Any, ...], AclPruneResult] = {}
        self.active_config_hash: str = ""
        self.invalidation_count: int = 0

    def invalidate_cache(self, new_config_hash: str = "") -> int:
        cleared = len(self._cache)
        self._cache.clear()
        if new_config_hash:
            self.active_config_hash = new_config_hash
        self.invalidation_count += 1
        return cleared

    def _evaluate_clause(
        self,
        principal: OperatorPrincipal,
        spec: ClauseAccessSpec,
        target_zone_filter: str | None = None,
        target_unit_filter: str | None = None,
    ) -> AclDenyRecord | None:
        if "*" not in principal.allowed_zones and spec.powerhouse_zone not in principal.allowed_zones:
            return AclDenyRecord(
                directive_id=spec.directive_id,
                edition_no=spec.edition_no,
                powerhouse_zone=spec.powerhouse_zone,
                unit_id=spec.unit_id,
                reason_code="DENY_ZONE_MISMATCH",
                detail=f"Operator {principal.operator_id} lacks access to powerhouse zone {spec.powerhouse_zone}",
            )

        if "*" not in principal.allowed_units and spec.unit_id not in principal.allowed_units:
            return AclDenyRecord(
                directive_id=spec.directive_id,
                edition_no=spec.edition_no,
                powerhouse_zone=spec.powerhouse_zone,
                unit_id=spec.unit_id,
                reason_code="DENY_UNIT_MISMATCH",
                detail=f"Operator {principal.operator_id} is not cleared for unit {spec.unit_id}",
            )

        op_rank = self.clearance_ranks.get(principal.clearance_level, 0)
        req_rank = self.clearance_ranks.get(spec.min_clearance, 999)
        if op_rank < req_rank:
            return AclDenyRecord(
                directive_id=spec.directive_id,
                edition_no=spec.edition_no,
                powerhouse_zone=spec.powerhouse_zone,
                unit_id=spec.unit_id,
                reason_code="DENY_CLEARANCE_INSUFFICIENT",
                detail=f"Clearance {principal.clearance_level} ({op_rank}) < required {spec.min_clearance} ({req_rank})",
            )

        if spec.required_permit and spec.required_permit not in principal.active_permits:
            return AclDenyRecord(
                directive_id=spec.directive_id,
                edition_no=spec.edition_no,
                powerhouse_zone=spec.powerhouse_zone,
                unit_id=spec.unit_id,
                reason_code="DENY_PERMIT_MISSING",
                detail=f"Missing active safety work permit {spec.required_permit}",
            )

        blocked_tags = sorted(principal.deny_tags & spec.risk_tags)
        if blocked_tags:
            return AclDenyRecord(
                directive_id=spec.directive_id,
                edition_no=spec.edition_no,
                powerhouse_zone=spec.powerhouse_zone,
                unit_id=spec.unit_id,
                reason_code="DENY_SAFETY_TAG_LOCKED",
                detail=f"Restricted risk tags for operator: {', '.join(blocked_tags)}",
            )

        if target_zone_filter and spec.powerhouse_zone != target_zone_filter:
            return AclDenyRecord(
                directive_id=spec.directive_id,
                edition_no=spec.edition_no,
                powerhouse_zone=spec.powerhouse_zone,
                unit_id=spec.unit_id,
                reason_code="FILTER_SCOPE_ZONE_MISMATCH",
                detail=f"Scoped query restricted to zone {target_zone_filter}",
            )

        if target_unit_filter and spec.unit_id != target_unit_filter:
            return AclDenyRecord(
                directive_id=spec.directive_id,
                edition_no=spec.edition_no,
                powerhouse_zone=spec.powerhouse_zone,
                unit_id=spec.unit_id,
                reason_code="FILTER_SCOPE_UNIT_MISMATCH",
                detail=f"Scoped query restricted to unit {target_unit_filter}",
            )

        return None

    @staticmethod
    def _corpus_fingerprint(records: list[dict[str, Any]]) -> str:
        minimal = [
            (
                str(r.get("directive_id", "")),
                int(r.get("edition_no", 1)),
                str(r.get("powerhouse_zone", "")),
                str(r.get("unit_id", "")),
                str(r.get("min_clearance", "")),
                str(r.get("required_permit", "")),
            )
            for r in records
        ]
        raw = json.dumps(minimal, ensure_ascii=False, sort_keys=True).encode("utf-8")
        return hashlib.sha256(raw).hexdigest()[:16]

    def prune_corpus(
        self,
        principal: OperatorPrincipal,
        directives: Iterable[dict[str, Any]],
        *,
        config_hash: str,
        target_zone_filter: str | None = None,
        target_unit_filter: str | None = None,
    ) -> AclPruneResult:
        """Prune directives before any scoring/ranking/snippet extraction."""
        if self.active_config_hash and self.active_config_hash != config_hash:
            self.invalidate_cache(config_hash)
        else:
            self.active_config_hash = config_hash

        directive_list = [dict(d) for d in directives]
        corpus_fp = self._corpus_fingerprint(directive_list)
        cache_key = (
            config_hash,
            principal.to_cache_key(),
            target_zone_filter or "",
            target_unit_filter or "",
            corpus_fp,
        )
        cached = self._cache.get(cache_key)
        if cached is not None:
            return AclPruneResult(
                operator_id=cached.operator_id,
                config_hash=cached.config_hash,
                cache_hit=True,
                authorized_records=cached.authorized_records,
                authorized_ids=cached.authorized_ids,
                denied_records=cached.denied_records,
                denied_ids=cached.denied_ids,
                total_input_count=cached.total_input_count,
                authorized_count=cached.authorized_count,
                denied_count=cached.denied_count,
            )

        authorized: list[dict[str, Any]] = []
        denied: list[AclDenyRecord] = []
        for raw in directive_list:
            spec = ClauseAccessSpec.from_dict(raw)
            deny = self._evaluate_clause(
                principal,
                spec,
                target_zone_filter=target_zone_filter,
                target_unit_filter=target_unit_filter,
            )
            if deny is not None:
                denied.append(deny)
            else:
                authorized.append(raw)

        result = AclPruneResult(
            operator_id=principal.operator_id,
            config_hash=config_hash,
            cache_hit=False,
            authorized_records=tuple(authorized),
            authorized_ids=frozenset(str(r["directive_id"]) for r in authorized),
            denied_records=tuple(denied),
            denied_ids=frozenset(d.directive_id for d in denied),
            total_input_count=len(directive_list),
            authorized_count=len(authorized),
            denied_count=len(denied),
        )
        self._cache[cache_key] = result
        return result

    def verify_no_leak(self, candidate_ids: Iterable[str], prune_result: AclPruneResult) -> list[str]:
        """Return any unauthorized directive IDs that leaked into downstream candidates."""
        return sorted(cid for cid in candidate_ids if cid in prune_result.denied_ids or cid not in prune_result.authorized_ids)
