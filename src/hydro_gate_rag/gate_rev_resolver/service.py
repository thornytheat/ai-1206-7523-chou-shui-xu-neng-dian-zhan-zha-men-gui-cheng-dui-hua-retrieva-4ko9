"""Tarjan SCC revision cycle breaker, UTC half-open [start, end) validator, and overlap arbiter."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any, Iterable

from .contracts import (
    OBSOLETE_STATUSES,
    BlockedDirective,
    DirectiveRevisionNode,
    OverlapConflict,
    RevisionResolutionResult,
)


def parse_utc_epoch_seconds(ts_str: str) -> int:
    """Parse ISO-8601 timestamp with Z or explicit offset into integer UTC epoch seconds."""
    if not isinstance(ts_str, str) or not ts_str.strip():
        raise ValueError("Timestamp string must be non-empty")
    normalized = ts_str.strip()
    if normalized.endswith("Z") or normalized.endswith("z"):
        normalized = normalized[:-1] + "+00:00"
    dt = datetime.fromisoformat(normalized)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.astimezone(timezone.utc).timestamp())


class GateRevResolverService:
    """Resolves valid non-superseded active directives with Tarjan cycle breaking and half-open windows."""

    def __init__(self) -> None:
        self._cache: dict[tuple[Any, ...], RevisionResolutionResult] = {}
        self.active_config_hash: str = ""
        self.invalidation_count: int = 0

    def invalidate_cache(self, new_config_hash: str = "") -> int:
        cleared = len(self._cache)
        self._cache.clear()
        if new_config_hash:
            self.active_config_hash = new_config_hash
        self.invalidation_count += 1
        return cleared

    @staticmethod
    def _tarjan_sccs(nodes: list[str], adj: dict[str, list[str]]) -> list[list[str]]:
        """Run Tarjan's strongly connected components algorithm on revision edges."""
        index_counter = 0
        indices: dict[str, int] = {}
        lowlink: dict[str, int] = {}
        stack: list[str] = []
        on_stack: set[str] = set()
        sccs: list[list[str]] = []

        def strongconnect(v: str) -> None:
            nonlocal index_counter
            indices[v] = index_counter
            lowlink[v] = index_counter
            index_counter += 1
            stack.append(v)
            on_stack.add(v)

            for w in adj.get(v, ()):
                if w not in indices:
                    strongconnect(w)
                    lowlink[v] = min(lowlink[v], lowlink[w])
                elif w in on_stack:
                    lowlink[v] = min(lowlink[v], indices[w])

            if lowlink[v] == indices[v]:
                comp: list[str] = []
                while True:
                    w = stack.pop()
                    on_stack.remove(w)
                    comp.append(w)
                    if w == v:
                        break
                sccs.append(comp)

        for node in sorted(nodes):
            if node not in indices:
                strongconnect(node)
        return sccs

    def _detect_and_break_cycles(
        self, node_map: dict[str, DirectiveRevisionNode]
    ) -> tuple[dict[str, list[str]], tuple[tuple[str, ...], ...], tuple[tuple[str, str], ...], set[str]]:
        """Detect cycles via Tarjan SCC and break weakest/oldest edges deterministically."""
        adj: dict[str, list[str]] = {did: [] for did in node_map}
        for did, node in node_map.items():
            for sup_id in node.supersedes_ids:
                if sup_id in node_map:
                    adj[did].append(sup_id)
            adj[did].sort()

        sccs = self._tarjan_sccs(list(node_map.keys()), adj)
        cycle_paths: list[tuple[str, ...]] = []
        broken_edges: list[tuple[str, str]] = []
        quarantined_nodes: set[str] = set()

        for comp in sccs:
            comp_set = set(comp)
            has_self_loop = len(comp) == 1 and comp[0] in adj.get(comp[0], ())
            if len(comp) > 1 or has_self_loop:
                ordered_comp = sorted(comp)
                cycle_paths.append(tuple(ordered_comp + [ordered_comp[0]]))
                quarantined_nodes.update(comp_set)
                # Break edges inside the SCC so Kahn/topological sort remains finite
                for src in ordered_comp:
                    kept: list[str] = []
                    for dst in adj[src]:
                        if dst in comp_set:
                            broken_edges.append((src, dst))
                        else:
                            kept.append(dst)
                    adj[src] = kept

        return adj, tuple(cycle_paths), tuple(broken_edges), quarantined_nodes

    @staticmethod
    def _topological_order(nodes: list[str], adj: dict[str, list[str]]) -> tuple[str, ...]:
        indegree: dict[str, int] = {n: 0 for n in nodes}
        for src in nodes:
            for dst in adj.get(src, ()):
                indegree[dst] = indegree.get(dst, 0) + 1
        ready = sorted(n for n, deg in indegree.items() if deg == 0)
        order: list[str] = []
        while ready:
            cur = ready.pop(0)
            order.append(cur)
            for nxt in sorted(adj.get(cur, ())):
                indegree[nxt] -= 1
                if indegree[nxt] == 0:
                    ready.append(nxt)
                    ready.sort()
        return tuple(order)

    def resolve_revisions(
        self,
        directives: Iterable[dict[str, Any]],
        *,
        as_of_utc: str | int,
        config_hash: str,
    ) -> RevisionResolutionResult:
        if isinstance(as_of_utc, str):
            as_of_epoch = parse_utc_epoch_seconds(as_of_utc)
        else:
            as_of_epoch = int(as_of_utc)

        if self.active_config_hash and self.active_config_hash != config_hash:
            self.invalidate_cache(config_hash)
        else:
            self.active_config_hash = config_hash

        raw_list = [dict(d) for d in directives]
        fp_src = [
            (
                str(d.get("directive_id", "")),
                int(d.get("edition_no", 1)),
                str(d.get("status", "")),
                str(d.get("effective_from", "")),
                str(d.get("effective_until", "")),
                tuple(d.get("supersedes_ids", ())),
            )
            for d in raw_list
        ]
        corpus_fp = hashlib.sha256(
            json.dumps(fp_src, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ).hexdigest()[:16]
        cache_key = (config_hash, as_of_epoch, corpus_fp)
        cached = self._cache.get(cache_key)
        if cached is not None:
            return RevisionResolutionResult(
                as_of_utc=cached.as_of_utc,
                config_hash=cached.config_hash,
                cache_hit=True,
                active_records=cached.active_records,
                active_ids=cached.active_ids,
                blocked_directives=cached.blocked_directives,
                blocked_ids=cached.blocked_ids,
                cycle_paths=cached.cycle_paths,
                broken_edges=cached.broken_edges,
                overlap_conflicts=cached.overlap_conflicts,
                topological_order=cached.topological_order,
            )

        node_map: dict[str, DirectiveRevisionNode] = {}
        for item in raw_list:
            node = DirectiveRevisionNode.from_dict(item)
            existing = node_map.get(node.directive_id)
            if existing is None or node.edition_no > existing.edition_no:
                node_map[node.directive_id] = node

        adj, cycle_paths, broken_edges, cycle_quarantined = self._detect_and_break_cycles(node_map)
        topo_order = self._topological_order(list(node_map.keys()), adj)

        # Pre-parse every half-open validity window once. Supersession is TIME-GATED: an
        # ACTIVE new edition whose own window has not started at as_of must not retroactively
        # mark the old edition as superseded (cross-clearance handover: the low-clearance old
        # edition stays queryable until the high-clearance replacement actually takes effect).
        def _window_covers_as_of(node: DirectiveRevisionNode) -> bool:
            try:
                start_epoch = parse_utc_epoch_seconds(node.effective_from)
                end_epoch = parse_utc_epoch_seconds(node.effective_until) if node.effective_until else None
            except ValueError:
                return False
            if end_epoch is not None and end_epoch <= start_epoch:
                return False
            return as_of_epoch >= start_epoch and (end_epoch is None or as_of_epoch < end_epoch)

        # Any directive referenced as superseded by an ACTIVE, cycle-free edition whose own
        # half-open window is effective at as_of is implicitly superseded at that instant.
        explicitly_superseded_by: dict[str, str] = {}
        for did, node in node_map.items():
            if node.status == "ACTIVE" and did not in cycle_quarantined and _window_covers_as_of(node):
                for sup_id in node.supersedes_ids:
                    explicitly_superseded_by.setdefault(sup_id, did)

        blocked: list[BlockedDirective] = []
        window_valid: list[tuple[DirectiveRevisionNode, int, int | None]] = []

        for did in sorted(node_map):
            node = node_map[did]
            if did in cycle_quarantined:
                blocked.append(
                    BlockedDirective(
                        directive_id=did,
                        edition_no=node.edition_no,
                        reason_code="BLOCKED_REVISION_CYCLE",
                        detail="Directive belongs to a cyclic supersedes chain",
                    )
                )
                continue

            if node.status in OBSOLETE_STATUSES:
                code = "BLOCKED_REVOKED" if node.status == "REVOKED" else "BLOCKED_SUPERSEDED"
                blocked.append(
                    BlockedDirective(
                        directive_id=did,
                        edition_no=node.edition_no,
                        reason_code=code,
                        detail=f"Directive status is {node.status}",
                    )
                )
                continue

            if did in explicitly_superseded_by:
                blocked.append(
                    BlockedDirective(
                        directive_id=did,
                        edition_no=node.edition_no,
                        reason_code="BLOCKED_SUPERSEDED",
                        detail=f"Superseded by active directive {explicitly_superseded_by[did]}",
                    )
                )
                continue

            start_epoch = parse_utc_epoch_seconds(node.effective_from)
            end_epoch = parse_utc_epoch_seconds(node.effective_until) if node.effective_until else None
            if end_epoch is not None and end_epoch <= start_epoch:
                blocked.append(
                    BlockedDirective(
                        directive_id=did,
                        edition_no=node.edition_no,
                        reason_code="BLOCKED_INVALID_WINDOW",
                        detail="effective_until must be strictly greater than effective_from",
                    )
                )
                continue

            # Strictly half-open interval [start_epoch, end_epoch)
            if as_of_epoch < start_epoch:
                blocked.append(
                    BlockedDirective(
                        directive_id=did,
                        edition_no=node.edition_no,
                        reason_code="BLOCKED_NOT_YET_EFFECTIVE",
                        detail=f"as_of_utc={as_of_epoch} < start_utc={start_epoch}",
                    )
                )
                continue

            if end_epoch is not None and as_of_epoch >= end_epoch:
                blocked.append(
                    BlockedDirective(
                        directive_id=did,
                        edition_no=node.edition_no,
                        reason_code="BLOCKED_EXPIRED_WINDOW",
                        detail=f"as_of_utc={as_of_epoch} >= end_utc={end_epoch} (half-open right boundary)",
                    )
                )
                continue

            window_valid.append((node, start_epoch, end_epoch))

        # Detect overlapping active windows within the same (clause_family, powerhouse_zone, unit_id)
        by_group: dict[tuple[str, str, str], list[tuple[DirectiveRevisionNode, int, int | None]]] = {}
        for entry in window_valid:
            n = entry[0]
            key = (n.clause_family, n.powerhouse_zone, n.unit_id)
            by_group.setdefault(key, []).append(entry)

        overlap_conflicts: list[OverlapConflict] = []
        final_active: list[dict[str, Any]] = []

        for key in sorted(by_group):
            group = sorted(
                by_group[key],
                key=lambda item: (item[0].edition_no, item[1], item[0].directive_id),
                reverse=True,
            )
            winner, w_start, w_end = group[0]
            final_active.append(winner.raw_record)
            for other, o_start, o_end in group[1:]:
                max_start = max(w_start, o_start)
                min_end: int | None
                if w_end is None and o_end is None:
                    min_end = None
                elif w_end is None:
                    min_end = o_end
                elif o_end is None:
                    min_end = w_end
                else:
                    min_end = min(w_end, o_end)

                overlaps = min_end is None or max_start < min_end
                if overlaps:
                    overlap_conflicts.append(
                        OverlapConflict(
                            clause_family=key[0],
                            powerhouse_zone=key[1],
                            unit_id=key[2],
                            winner_id=winner.directive_id,
                            quarantined_id=other.directive_id,
                            overlap_start_utc=max_start,
                            overlap_end_utc=min_end,
                        )
                    )
                blocked.append(
                    BlockedDirective(
                        directive_id=other.directive_id,
                        edition_no=other.edition_no,
                        reason_code="BLOCKED_OVERLAP_CONFLICT",
                        detail=f"Quarantined due to active window overlap with {winner.directive_id}",
                    )
                )

        final_active.sort(key=lambda r: str(r["directive_id"]))
        blocked.sort(key=lambda b: b.directive_id)

        result = RevisionResolutionResult(
            as_of_utc=as_of_epoch,
            config_hash=config_hash,
            cache_hit=False,
            active_records=tuple(final_active),
            active_ids=frozenset(str(r["directive_id"]) for r in final_active),
            blocked_directives=tuple(blocked),
            blocked_ids=frozenset(b.directive_id for b in blocked),
            cycle_paths=cycle_paths,
            broken_edges=broken_edges,
            overlap_conflicts=tuple(overlap_conflicts),
            topological_order=topo_order,
        )
        self._cache[cache_key] = result
        return result
