"""Instance-path helpers for surfacing moduletype issues at real invocations.

In SattLine a source file that declares a ``MODULETYPE`` always contains an
invocation of it too, and SattLine removes moduletypes that have no invocation.
Analyzer passes that study a moduletype body once therefore currently attribute
their findings to a synthetic ``TypeDef:Name`` module path, which is invisible
to SattLine engineers. These helpers map such paths back to the first real
invocation (instance) in the analyzed picture. Reverse consumers loaded only to
measure usage are deliberately excluded, so a finding never names a unit that
was not part of the run.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import fields, is_dataclass, replace

from sattlint.parser_api import (
    BasePicture,
    FrameModule,
    ModuleTypeDef,
    ModuleTypeInstance,
    SingleModule,
)

from ...models.project_graph import ProjectGraph
from ...utils.casefolding import identifier_key, unit_key
from .ast_node_helpers import is_object_mapping, is_object_sequence
from .target_origin import build_target_origin_filter_for_basepicture

_TYPEDEF_PREFIX = "TypeDef:"
_TYPEDEF_PREFIX_LENGTH = len(_TYPEDEF_PREFIX)
_TYPEDEF_TOKEN_RE = re.compile(r"TypeDef:([A-Za-z_][A-Za-z0-9_]*)", re.IGNORECASE)

#: The module kinds a tree walk can descend into.
type ModuleTree = SingleModule | FrameModule | ModuleTypeInstance

#: The module-type definition identity the project graph also uses.
type DefinitionIdentity = tuple[str, str, str]


def is_typedef_segment(segment: str) -> bool:
    """Whether a path segment names a module-type definition, in any case.

    String analysis upper-cases its display paths, so ``TYPEDEF:Name`` and
    ``TypeDef:Name`` both name a definition.
    """
    return identifier_key(segment[:_TYPEDEF_PREFIX_LENGTH]) == identifier_key(_TYPEDEF_PREFIX)


def _typedef_name(segment: str) -> str:
    return segment[_TYPEDEF_PREFIX_LENGTH:]


def _walk_modules(
    modules: Iterable[ModuleTree],
    path: list[str],
    out: dict[str, list[list[str]]],
) -> None:
    for mod in modules or []:
        child_path = [*path, mod.header.name]
        if isinstance(mod, ModuleTypeInstance):
            moduletype_name = getattr(mod, "moduletype_name", "") or ""
            if moduletype_name:
                out.setdefault(identifier_key(moduletype_name), []).append(child_path)
        _walk_modules(getattr(mod, "submodules", None) or (), child_path, out)
        _walk_moduletype_defs(getattr(mod, "moduletype_defs", None) or (), child_path, out)


def _walk_moduletype_defs(
    moduletype_defs: Iterable[ModuleTypeDef],
    path: list[str],
    out: dict[str, list[list[str]]],
) -> None:
    for mt in moduletype_defs or []:
        typedef_path = [*path, f"TypeDef:{mt.name}"]
        _walk_modules(getattr(mt, "submodules", None) or (), typedef_path, out)
        _walk_moduletype_defs(getattr(mt, "moduletype_defs", None) or (), typedef_path, out)


def collect_instance_paths(
    base_picture: BasePicture,
    graph: ProjectGraph | None = None,
) -> dict[str, list[list[str]]]:
    """Map each moduletype name to every instance path found, keyed by language identity.

    Instances are collected from the whole module tree, including moduletype
    bodies (a typedef can only be invoked from within another typedef or a
    module), using the same ``TypeDef:`` prefixed paths the analyzers use.
    """
    out: dict[str, list[list[str]]] = {}
    root_name = base_picture.header.name
    _walk_modules(getattr(base_picture, "submodules", None) or (), [root_name], out)
    _walk_moduletype_defs(getattr(base_picture, "moduletype_defs", None) or (), [root_name], out)
    if graph is not None:
        view = graph.view
        base_name = view.program_name_for(base_picture)
        for name, bp in view.program_pictures().items():
            if bp is base_picture or name == base_name:
                continue
            bp_name = bp.header.name
            _walk_modules(getattr(bp, "submodules", None) or (), [bp_name], out)
            _walk_moduletype_defs(getattr(bp, "moduletype_defs", None) or (), [bp_name], out)
    return out


def typedefs_to_walk_from_root(
    base_picture: BasePicture,
    moduletypes: Iterable[ModuleTypeDef],
) -> list[ModuleTypeDef]:
    """Module types whose definition still needs a walk from a synthetic root.

    A type the picture reaches from its module tree, directly or through
    another type it instantiates, is walked at that invocation, so its root
    definition must not be walked again. A type named only inside an
    uninstantiated type's body has no invocation anywhere. Walking one member
    of such a group reaches the rest, so the group's lexicographically first
    name is chosen and the members it reaches are skipped.

    An instance inside a type that is not among ``moduletypes``, such as a
    library-owned type, is not a reported invocation: this walk never visits
    that body, so the invoked type still needs its synthetic-root walk under a
    ``TypeDef:`` path. Treating that edge as an invocation would drop its
    findings instead of reporting them.

    Duplicate names keep the first definition. The order is by language
    identity key, so the choice does not depend on declaration order.
    """
    definitions: dict[str, ModuleTypeDef] = {}
    for moduletype in moduletypes:
        definitions.setdefault(identifier_key(moduletype.name), moduletype)
    if not definitions:
        return []

    edges: dict[str, set[str]] = {key: set() for key in definitions}
    invoked_from_tree: set[str] = set()
    for name, paths in collect_instance_paths(base_picture).items():
        for path in paths:
            enclosing = _enclosing_typedef_key(path)
            if enclosing is None:
                if name in definitions:
                    invoked_from_tree.add(name)
                continue
            if enclosing in edges:
                edges[enclosing].add(name)

    reachable = _reachable_keys(invoked_from_tree, edges)

    ordered: list[ModuleTypeDef] = []
    covered: set[str] = set()
    for key in sorted(definitions):
        if key in reachable or key in covered:
            continue
        ordered.append(definitions[key])
        covered |= _reachable_keys({key}, edges)
    return ordered


def _enclosing_typedef_key(path: list[str]) -> str | None:
    for segment in reversed(path[:-1]):
        if is_typedef_segment(segment):
            return identifier_key(_typedef_name(segment))
    return None


def _reachable_keys(start: Iterable[str], edges: Mapping[str, set[str]]) -> set[str]:
    reached: set[str] = set()
    pending = list(start)
    while pending:
        key = pending.pop()
        if key in reached:
            continue
        reached.add(key)
        pending.extend(edges.get(key, ()))
    return reached


def _definition_identity(moduletype: ModuleTypeDef) -> DefinitionIdentity:
    """The identity a definition keeps across libraries and source files."""
    return (
        unit_key(moduletype.origin_lib or ""),
        unit_key(moduletype.origin_file or ""),
        identifier_key(moduletype.name),
    )


def scoped_analysis_basepicture(
    base_picture: BasePicture,
    *,
    analyzed_target_is_library: bool = False,
    graph: ProjectGraph | None = None,
) -> BasePicture:
    """The definitions analyzers may walk for one target.

    The project view merges every moduletype from the dependency closure into
    the base picture so resolution can bind any instance. Analysis must not
    walk dependency code the target never invokes, so this view keeps the
    target's own definitions plus the transitive closure of module types
    instantiated from its module tree. The full graph remains available for
    resolution, graphics, and reverse lookup.

    Definitions are kept by identity, not by name. When an invoked name has
    several definitions in the merged picture, every one of them is kept so
    :func:`select_moduletype_def_strict` can apply the privacy filter and
    report ambiguity. Collapsing them by name here would decide the lookup
    before the resolver sees the candidates. The identity also merges a
    definition that appears twice with the same library, file, and name.

    ``build_analysis_context`` fills a missing ``origin_file``/``origin_lib``
    from the graph. The scope is decided before that context exists, so the same
    fallback runs here; otherwise a picture loaded without origin metadata would
    treat none of its own definitions as roots.
    """
    resolved = base_picture
    if graph is not None:
        root_origin = graph.view.origin_for_basepicture(base_picture)
        if root_origin is not None:
            origin_file = base_picture.origin_file or root_origin.origin_file
            origin_lib = base_picture.origin_lib or root_origin.library_name
            if origin_file != base_picture.origin_file or origin_lib != base_picture.origin_lib:
                resolved = replace(base_picture, origin_file=origin_file, origin_lib=origin_lib)
    raw_definitions = getattr(resolved, "moduletype_defs", None)
    if not raw_definitions:
        # Test doubles and ast-only stubs carry no definition table.
        return resolved
    is_root = build_target_origin_filter_for_basepicture(
        resolved,
        analyzed_target_is_library=analyzed_target_is_library,
    )
    definitions: dict[DefinitionIdentity, ModuleTypeDef] = {}
    for moduletype in raw_definitions:
        key = _definition_identity(moduletype)
        existing = definitions.get(key)
        if existing is None or (is_root(moduletype) and not is_root(existing)):
            definitions[key] = moduletype

    by_name: dict[str, list[ModuleTypeDef]] = {}
    for moduletype in definitions.values():
        by_name.setdefault(identifier_key(moduletype.name), []).append(moduletype)

    included: dict[DefinitionIdentity, ModuleTypeDef] = {}
    queue: list[ModuleTypeDef] = []

    def include(moduletype: ModuleTypeDef) -> None:
        key = _definition_identity(moduletype)
        if key in included:
            return
        included[key] = moduletype
        queue.append(moduletype)

    for moduletype in definitions.values():
        if is_root(moduletype):
            include(moduletype)

    def visit_modules(modules: Iterable[ModuleTree]) -> None:
        for module in modules or ():
            if isinstance(module, ModuleTypeInstance):
                name = identifier_key(getattr(module, "moduletype_name", "") or "")
                # Keep every candidate for the name so resolution can still see
                # the privacy and ambiguity the merged picture declares.
                for target in by_name.get(name, ()):
                    include(target)
            visit_modules(getattr(module, "submodules", None) or ())

    visit_modules(getattr(resolved, "submodules", None) or ())
    while queue:
        visit_modules(getattr(queue.pop(), "submodules", None) or ())
    return replace(resolved, moduletype_defs=list(included.values()))


def rewrite_typedef_paths[RecordT](
    records: Iterable[RecordT],
    base_picture: BasePicture,
) -> list[RecordT]:
    """Return copies of ``records`` with ``TypeDef:Name`` segments resolved.

    Frozen report records are never mutated: each record whose module path
    mentions a moduletype is rebuilt through ``dataclasses.replace`` and the
    caller rebinds its own collection. Also rewrites the same ``TypeDef:Name``
    tokens inside a record's message and ``data`` so leaf text agrees with the
    rewritten branch. Only invocations inside the analyzed picture are used: a
    reverse consumer or dependency that happens to invoke the same type is
    outside the reported target, and routing a finding through its tree would
    name a unit the user did not analyze. Every module type is instantiated in
    the unit that defines it, so a target-owned type always resolves to the
    invocation in that unit. A typedef path that still cannot be resolved names
    dependency code outside the analyzed scope; its findings are dropped instead
    of being reported under a synthetic definition path.
    """
    index: dict[str, list[list[str]]] | None = None
    rewritten_records: list[RecordT] = []
    for record in records:
        module_path = getattr(record, "module_path", None)
        if not is_object_sequence(module_path):
            rewritten_records.append(record)
            continue
        if not any(isinstance(segment, str) and is_typedef_segment(segment) for segment in module_path):
            rewritten_records.append(record)
            continue
        if index is None:
            index = collect_instance_paths(base_picture)
        rewritten = _rewrite_typedef_record(record, module_path, index)
        rewritten_path = getattr(rewritten, "module_path", None)
        if is_object_sequence(rewritten_path) and any(
            isinstance(segment, str) and is_typedef_segment(segment) for segment in rewritten_path
        ):
            continue
        rewritten_records.append(rewritten)
    return rewritten_records


def _rewrite_typedef_record[RecordT](
    record: RecordT,
    module_path: list[object] | tuple[object, ...],
    index: Mapping[str, list[list[str]]],
) -> RecordT:
    if not is_dataclass(record) or isinstance(record, type):
        # Only dataclass records can be rebuilt without touching shared
        # state. Any other record keeps its path, and the caller drops it when a
        # typedef segment remains.
        return record

    rewritten_path = _rewrite_typedef_path(list(module_path), index)
    updates: dict[str, object] = {
        "module_path": tuple(rewritten_path) if isinstance(module_path, tuple) else rewritten_path,
    }
    field_names = {field_info.name for field_info in fields(record)}

    if "message" in field_names:
        message = getattr(record, "message", None)
        if isinstance(message, str) and message:
            rewritten_message = _replace_typedef_tokens(message, index)
            if rewritten_message != message:
                updates["message"] = rewritten_message

    if "data" in field_names:
        data = getattr(record, "data", None)
        if is_object_mapping(data):
            updates["data"] = {key: _replace_typedef_tokens(value, index) for key, value in data.items()}

    return replace(record, **updates)


def _rewrite_typedef_path(
    module_path: list[object],
    index: Mapping[str, list[list[str]]],
) -> list[str]:
    """Resolve ``TypeDef:Name`` segments to their first invocation path.

    Iterates to a fixpoint so nested typedefs (an instance inside another
    typedef's body) resolve to the full invocation chain. Segments whose typedef
    has no invocation anywhere in the graph are left unchanged.
    """
    current = [str(segment) for segment in module_path]
    for _ in range(len(current) + 1):
        rewritten: list[str] = []
        changed = False
        for segment in current:
            if is_typedef_segment(segment):
                paths = index.get(identifier_key(_typedef_name(segment)))
                if paths:
                    rewritten.extend(paths[0][1:])
                    changed = True
                else:
                    rewritten.append(segment)
            else:
                rewritten.append(segment)
        if not changed:
            break
        current = rewritten
    return current


def _replace_typedef_tokens(value: object, index: Mapping[str, list[list[str]]]) -> object:
    if isinstance(value, str):
        text = value
        for _ in range(10):
            rewritten = _TYPEDEF_TOKEN_RE.sub(
                lambda match: _typedef_replacement(match.group(1), index),
                text,
            )
            if rewritten == text:
                break
            text = rewritten
        return text
    if is_object_sequence(value):
        if isinstance(value, tuple):
            return tuple(_replace_typedef_tokens(item, index) for item in value)
        return [_replace_typedef_tokens(item, index) for item in value]
    if is_object_mapping(value):
        return {str(key): _replace_typedef_tokens(item, index) for key, item in value.items()}
    return value


def _typedef_replacement(moduletype_name: str, index: Mapping[str, list[list[str]]]) -> str:
    paths = index.get(identifier_key(moduletype_name))
    if not paths:
        return f"TypeDef:{moduletype_name}"
    instance_tail = paths[0][1:]
    if not instance_tail:
        return f"TypeDef:{moduletype_name}"
    return ".".join(instance_tail)


__all__ = [
    "collect_instance_paths",
    "is_typedef_segment",
    "rewrite_typedef_paths",
    "scoped_analysis_basepicture",
    "typedefs_to_walk_from_root",
]
