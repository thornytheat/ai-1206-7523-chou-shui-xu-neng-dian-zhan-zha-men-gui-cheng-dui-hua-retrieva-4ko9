"""Edition vault service coordinating SQLite WAL optimistic locks and downstream cache invalidation."""

from __future__ import annotations

from typing import Any

from ..gate_rev_resolver.service import GateRevResolverService
from ..hoist_cite_ledger.service import HoistCiteLedgerService
from ..plant_acl_pruner.service import PlantAclPrunerService
from ..vault_wal_db import HydroWalDatabase
from .contracts import EditionSnapshot, EditionTransitionCommand, EditionTransitionReceipt


class PumpedEditionVaultService:
    """Manages directive edition lifecycle and broadcasts config_hash invalidations."""

    def __init__(
        self,
        wal_db: HydroWalDatabase,
        acl_pruner: PlantAclPrunerService | None = None,
        rev_resolver: GateRevResolverService | None = None,
        cite_ledger: HoistCiteLedgerService | None = None,
    ) -> None:
        self.wal_db = wal_db
        self.acl_pruner = acl_pruner
        self.rev_resolver = rev_resolver
        self.cite_ledger = cite_ledger

    def attach_cache_targets(
        self,
        *,
        acl_pruner: PlantAclPrunerService | None = None,
        rev_resolver: GateRevResolverService | None = None,
        cite_ledger: HoistCiteLedgerService | None = None,
    ) -> None:
        if acl_pruner is not None:
            self.acl_pruner = acl_pruner
        if rev_resolver is not None:
            self.rev_resolver = rev_resolver
        if cite_ledger is not None:
            self.cite_ledger = cite_ledger

    def _broadcast_invalidation(self, new_config_hash: str) -> tuple[str, ...]:
        invalidated: list[str] = []
        if self.acl_pruner is not None:
            self.acl_pruner.invalidate_cache(new_config_hash)
            invalidated.append("plant_acl_pruner")
        if self.rev_resolver is not None:
            self.rev_resolver.invalidate_cache(new_config_hash)
            invalidated.append("gate_rev_resolver")
        if self.cite_ledger is not None:
            self.cite_ledger.invalidate_cache(new_config_hash)
            invalidated.append("hoist_cite_ledger")
        return tuple(invalidated)

    def seed_initial_directives(self, directives: list[dict[str, Any]], actor_id: str = "seed_loader") -> EditionSnapshot:
        health = self.wal_db.seed_directives(directives, actor_id=actor_id)
        self._broadcast_invalidation(health.config_digest)
        return self.get_snapshot()

    def transition(self, command: EditionTransitionCommand) -> EditionTransitionReceipt:
        command.validate()
        payload = dict(command.directive_payload)
        payload["directive_id"] = command.directive_id

        tx_out = self.wal_db.apply_edition_transition(
            expected_version=command.expected_version,
            action=command.action,
            directive_payload=payload,
            actor_id=command.actor_id,
            reason=command.reason,
        )
        new_hash = str(tx_out["new_config_digest"])
        invalidated = self._broadcast_invalidation(new_hash)
        return EditionTransitionReceipt(
            directive_id=str(tx_out["directive_id"]),
            action=str(tx_out["action"]),
            from_edition=int(tx_out["from_edition"]),
            to_edition=int(tx_out["to_edition"]),
            prev_epoch=int(tx_out["prev_epoch"]),
            new_epoch=int(tx_out["new_epoch"]),
            prev_config_hash=str(tx_out["prev_config_digest"]),
            new_config_hash=new_hash,
            invalidated_modules=invalidated,
            updated_utc=str(tx_out["updated_utc"]),
        )

    def publish_directive(
        self,
        *,
        directive_payload: dict[str, Any],
        expected_version: int,
        actor_id: str,
        reason: str = "publish_new_edition",
    ) -> EditionTransitionReceipt:
        did = str(directive_payload.get("directive_id", "")).strip()
        cmd = EditionTransitionCommand(
            action="publish",
            directive_id=did,
            expected_version=expected_version,
            actor_id=actor_id,
            reason=reason,
            directive_payload=directive_payload,
        )
        return self.transition(cmd)

    def supersede_directive(
        self,
        *,
        directive_id: str,
        replacement_payload: dict[str, Any] | None,
        expected_version: int,
        actor_id: str,
        reason: str = "supersede_obsolete_directive",
    ) -> EditionTransitionReceipt:
        payload: dict[str, Any] = {"directive_id": directive_id}
        if replacement_payload is not None:
            payload["replacement"] = dict(replacement_payload)
        cmd = EditionTransitionCommand(
            action="supersede",
            directive_id=directive_id,
            expected_version=expected_version,
            actor_id=actor_id,
            reason=reason,
            directive_payload=payload,
        )
        return self.transition(cmd)

    def revoke_directive(
        self,
        *,
        directive_id: str,
        expected_version: int,
        actor_id: str,
        reason: str = "revoke_unsafe_directive",
    ) -> EditionTransitionReceipt:
        cmd = EditionTransitionCommand(
            action="revoke",
            directive_id=directive_id,
            expected_version=expected_version,
            actor_id=actor_id,
            reason=reason,
            directive_payload={"directive_id": directive_id},
        )
        return self.transition(cmd)

    def get_snapshot(self) -> EditionSnapshot:
        health = self.wal_db.get_health()
        directives = tuple(self.wal_db.list_directives())
        transitions = tuple(self.wal_db.list_transitions())
        return EditionSnapshot(
            epoch_seq=health.epoch_seq,
            config_hash=health.config_digest,
            degraded_fallback=health.degraded_fallback,
            active_db_path=health.active_path,
            directives=directives,
            transitions=transitions,
        )
