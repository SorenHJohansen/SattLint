"""Test helpers for walking analyzer alias links."""

from __future__ import annotations

from sattlint.parser_api import Variable


def find_all_aliases(
    target_var: Variable,
    alias_links: list[tuple[Variable, Variable, str]],
    debug: bool = False,
) -> list[tuple[Variable, str]]:
    del debug
    aliases: list[tuple[Variable, str]] = []
    to_visit: list[tuple[Variable, str]] = [(target_var, "")]
    visited: list[tuple[Variable, str]] = []
    traversed_self_links: set[tuple[int, str]] = set()

    while to_visit:
        current, current_prefix = to_visit.pop()

        if any(current is variable and current_prefix == prefix for variable, prefix in visited):
            continue

        visited.append((current, current_prefix))
        aliases.append((current, current_prefix))

        for parent, child, mapping_name in alias_links:
            if parent is not current:
                continue
            if child is parent:
                self_link_key = (id(parent), mapping_name)
                if self_link_key in traversed_self_links:
                    continue
                traversed_self_links.add(self_link_key)
            if current_prefix and mapping_name:
                new_prefix = f"{current_prefix}.{mapping_name}"
            elif current_prefix:
                new_prefix = current_prefix
            else:
                new_prefix = mapping_name
            if any(child is variable and new_prefix == prefix for variable, prefix in visited):
                continue
            to_visit.append((child, new_prefix))

    return [(variable, prefix) for variable, prefix in aliases if variable is not target_var]


def find_all_aliases_upstream(
    target_var: Variable,
    alias_links: list[tuple[Variable, Variable, str]],
) -> list[tuple[Variable, str]]:
    to_visit: list[tuple[Variable, str]] = [(target_var, "")]
    visited: list[tuple[Variable, str]] = []

    while to_visit:
        current, current_prefix = to_visit.pop()

        if any(current is variable and current_prefix == prefix for variable, prefix in visited):
            continue

        visited.append((current, current_prefix))

        for parent, child, mapping_name in alias_links:
            if child is current:
                if current_prefix and mapping_name:
                    new_prefix = f"{mapping_name}.{current_prefix}"
                elif mapping_name:
                    new_prefix = mapping_name
                else:
                    new_prefix = current_prefix
                to_visit.append((parent, new_prefix))

    return [(variable, prefix) for variable, prefix in visited if variable is not target_var]
