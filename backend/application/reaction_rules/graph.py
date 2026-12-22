"""Static dependency graph of reaction rules (spec 4.2). Pure, DB-free.

Nodes are ``(item_type, field)``; an edge means "a change of the first can
change the second".
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from application.reaction_rules.expression import Expression, parse_expression
from application.filter_ast import FilterError

Node = tuple[str, str]


class _AnyField:
    """Field set that accepts every name: only dependencies matter here."""

    def __contains__(self, name: object) -> bool:
        return True

    def __iter__(self):  # pragma: no cover - Collection protocol
        return iter(())

    def __len__(self) -> int:  # pragma: no cover - Collection protocol
        return 0


def find_cycle(edges: Iterable[tuple[Node, Node]]) -> list[Node] | None:
    """Return one cycle as ``[n1, n2, ..., n1]``, or ``None``."""
    graph: dict[Node, set[Node]] = {}
    for source, target in edges:
        graph.setdefault(source, set()).add(target)
    done: set[Node] = set()
    for start in sorted(graph):
        if start in done:
            continue
        # Iterative DFS: the graph size is user-controlled.
        path = [start]
        stack = [iter(sorted(graph.get(start, ())))]
        while stack:
            node = next(stack[-1], None)
            if node is None:
                stack.pop()
                done.add(path.pop())
            elif node in path:
                return path[path.index(node) :] + [node]
            elif node not in done:
                path.append(node)
                stack.append(iter(sorted(graph.get(node, ()))))
    return None


def linked_types(
    catalog: Mapping[str, Mapping[str, Any]],
    link_type: str,
    direction: str,
    item_type: str,
) -> frozenset[str]:
    """Item types reachable from *item_type* (superset from ``allowed_pairs``)."""
    from persistence.artifact_backing import ARTIFACT_TYPE_MODELS

    own, other = (
        ("source_type", "target_type")
        if direction == "outgoing"
        else ("target_type", "source_type")
    )
    found: set[str] = set()
    for pair in catalog.get(link_type, {}).get("allowed_pairs", []):
        if pair[own].split(":")[0] not in (item_type, "*"):
            continue
        target = pair[other].split(":")[0]
        found.update(ARTIFACT_TYPE_MODELS if target == "*" else (target,))
    return frozenset(found)


def rule_expressions(rule: Any) -> list[Expression]:
    """Condition and ``set_value`` expressions of *rule*; unparsable ones skipped."""
    texts = [rule.condition] + [
        action.get("expression")
        for action in rule.actions
        if action.get("type") == "set_value"
    ]
    parsed = []
    for text in texts:
        if not text:
            continue
        try:
            parsed.append(parse_expression(text, _AnyField()))
        except FilterError:
            continue
    return parsed


def set_targets(rule: Any) -> list[str]:
    return [a["attribute"] for a in rule.actions if a.get("type") == "set_value"]


def rule_edges(
    rules: Sequence[Any], catalog: Mapping[str, Mapping[str, Any]]
) -> list[tuple[Node, Node]]:
    """Edges of one effective rule set."""
    edges: list[tuple[Node, Node]] = []
    for rule in rules:
        own = rule.item_type
        reads: set[Node] = set()
        for expression in rule_expressions(rule):
            reads.update((own, name) for name in expression.reads)
            for link_type, direction, attribute in expression.linked_reads:
                if attribute is None:
                    continue
                reads.update(
                    (target, attribute)
                    for target in linked_types(catalog, link_type, direction, own)
                )
        edges.extend(
            (source, (own, target))
            for source in reads
            for target in set_targets(rule)
        )
        for action in rule.actions:
            if action.get("type") != "recompute_linked":
                continue
            triggers = reads | {
                (own, name) for name in rule.trigger.get("fields", [])
            }
            edges.extend(
                (source, (other.item_type, target))
                for other in rules
                if other.item_type == action.get("item_type")
                for target in set_targets(other)
                for source in triggers
            )
    return edges
