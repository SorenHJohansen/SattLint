"""Non-STATE cross-site write conflict collection inside the dataflow analyzer.

A non-STATE variable written from two or more continuous scan sites that can be
active in the same scan is an unordered write conflict. Equation blocks run
every scan. Steps run in their own sequence, so two steps in one sequence are
mutually exclusive while steps in different sequences, and steps in sibling
branches of a parallel block, are concurrent.

Only sequence membership, parallel-branch membership, and provably disjoint
guards on equation branches prove that two sites cannot run together. Guards
are read conservatively: a comparison against a literal and its negated form
contribute facts, a conjunction contributes each operand, and a disjunction or
an unrecognized condition contributes none, so an unknown guard never hides a
write.

Two writing equations also produce a dead-overwrite finding, because the later
write replaces the earlier one within the same scan. Both findings are kept:
the overwrite is an error about the order inside one scan, and the multi-site
warning is about sites that run independently. They describe the same site pair
from different angles, so do not read the pair as two separate defects.
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from collections.abc import Sequence as SequenceABC
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sattlint.parser_api import (
    Assignment,
    FrameModule,
    FuncCall,
    FuncCallStmt,
    IfStmt,
    ModuleCode,
    ModuleTypeDef,
    ModuleTypeInstance,
    Sequence,
    SFCAlternative,
    SFCFork,
    SFCParallel,
    SFCStep,
    SFCSubsequence,
    SFCTransition,
    SFCTransitionSub,
    SingleModule,
    VarRef,
    walk,
)

from ...core.call_signatures import resolve_call_signature
from ...resolution.common import resolve_moduletype_def_strict
from ...resolution.scope import ScopeContext
from ...utils.casefolding import identifier_key
from ..shared.ast_node_helpers import sequence_as_list as _sequence_as_list
from ..shared.dependency_moduletype_usage import (
    dependency_mapping_accesses,
    dependency_parameter_usage,
    dependency_write_site_accesses,
)
from ..shared.guard_constraints import GuardConstraint, extract_guard_constraints, guard_sets_are_exclusive
from ..shared.instance_paths import typedefs_to_walk_from_root

if TYPE_CHECKING:
    from . import DataflowAnalyzer

_READ = "read"
_WRITE = "write"

# A write site is one continuous site in one module. ``sequence_key`` is the
# sequence that owns a step site, or ``None`` for an equation block, which is
# active in every scan.
type _SiteKey = tuple[tuple[str, ...], tuple[str, ...] | None, str]


@dataclass(frozen=True)
class _SiteAccess:
    module_path: tuple[str, ...]
    symbol_key: tuple[str, ...]
    symbol_display: str
    decl_module_path: tuple[str, ...]
    is_state_variable: bool
    continuous_site: str | None
    kind: str
    site: str
    sequence_key: tuple[str, ...] | None = None
    guard_facts: frozenset[GuardConstraint] = frozenset()


@dataclass(slots=True)
class _SiteGroup:
    """Every access that shares a conflicting symbol path."""

    representative: tuple[str, ...]
    decl_module_path: tuple[str, ...]
    display: str
    actions: dict[_SiteKey, set[str]]
    sites: dict[_SiteKey, set[str]]
    write_guards: dict[_SiteKey, set[frozenset[GuardConstraint]]]
    write_symbols: dict[_SiteKey, set[tuple[str, ...]]]

    def guard_facts_by_site(self) -> dict[_SiteKey, frozenset[GuardConstraint]]:
        """The facts every write at each site requires, or none when it varies.

        Intersecting the guard sets of all writes at one site is sound: a fact
        shared by every write there holds whenever that site writes anything.
        A site whose writes disagree therefore proves nothing about itself.
        """
        guards: dict[_SiteKey, frozenset[GuardConstraint]] = {}
        for site_key, guard_sets in self.write_guards.items():
            iterator = iter(guard_sets)
            empty: frozenset[GuardConstraint] = frozenset()
            merged: frozenset[GuardConstraint] = next(iterator, empty)
            for guard_set in iterator:
                merged &= guard_set
            guards[site_key] = merged
        return guards


def _group_site_accesses(accesses: list[_SiteAccess]) -> list[_SiteGroup]:
    """Group accesses by the symbol path a prefix conflict would report.

    Two accesses conflict when one symbol path is a prefix of the other, so
    every access joins the group of each of its own prefixes that another
    eligible access also uses. Symbol keys carry the declaring module path, so
    the key set is shared across modules: two children that reach the same
    parent record must land in one group even when their own module paths
    differ. A group can also contain disjoint field writes through a shared
    prefix such as a whole-record read, so a conflict still requires the two
    writes to overlap on their concrete symbol keys.
    """
    eligible = [access for access in accesses if not access.is_state_variable and access.continuous_site is not None]

    symbol_keys: set[tuple[str, ...]] = {access.symbol_key for access in eligible}
    first_by_key: dict[tuple[str, ...], _SiteAccess] = {}
    for access in eligible:
        first_by_key.setdefault(access.symbol_key, access)

    groups: dict[tuple[str, ...], _SiteGroup] = {}
    for access in eligible:
        for size in range(1, len(access.symbol_key) + 1):
            prefix = access.symbol_key[:size]
            if prefix not in symbol_keys:
                continue
            group = groups.get(prefix)
            if group is None:
                group = _SiteGroup(
                    representative=prefix,
                    decl_module_path=access.decl_module_path,
                    display=first_by_key[prefix].symbol_display,
                    actions=defaultdict(set),
                    sites=defaultdict(set),
                    write_guards=defaultdict(set),
                    write_symbols=defaultdict(set),
                )
                groups[prefix] = group
            site_key: _SiteKey = (access.module_path, access.sequence_key, str(access.continuous_site))
            group.actions[site_key].add(access.kind)
            if access.kind == _WRITE:
                group.write_guards[site_key].add(access.guard_facts)
                group.write_symbols[site_key].add(access.symbol_key)
            if access.site:
                group.sites[site_key].add(access.site)

    comparable: dict[tuple[tuple[str, ...], tuple[str, ...]], _SiteGroup] = {}
    for group in groups.values():
        key = (group.representative, group.decl_module_path)
        existing = comparable.get(key)
        if existing is None:
            comparable[key] = group
            continue
        for site_key, kinds in group.actions.items():
            existing.actions[site_key] |= kinds
        for site_key, sites in group.sites.items():
            existing.sites[site_key] |= sites
        for site_key, guard_sets in group.write_guards.items():
            existing.write_guards[site_key] |= guard_sets
        for site_key, symbols in group.write_symbols.items():
            existing.write_symbols[site_key] |= symbols

    return sorted(comparable.values(), key=lambda group: str(group.representative))


def _write_symbols_overlap(left: set[tuple[str, ...]], right: set[tuple[str, ...]]) -> bool:
    """Whether one write covers a symbol path the other write also covers."""
    for left_key in left:
        for right_key in right:
            shorter, longer = (left_key, right_key) if len(left_key) <= len(right_key) else (right_key, left_key)
            if longer[: len(shorter)] == shorter:
                return True
    return False


def _sites_can_share_a_scan(
    left: _SiteKey,
    right: _SiteKey,
    guard_facts_by_site: dict[_SiteKey, frozenset[GuardConstraint]],
) -> bool:
    """Whether two write sites can both be active in one scan.

    An equation block is active in every scan, unless its guard cannot hold
    together with the other equation site's guard. A step site belongs to one
    sequence, and SattLine runs the steps of a sequence one at a time, so two
    sites in the same sequence are never compared. Different sequences, and
    sibling branches of one parallel block, run concurrently, so their step
    sites are.
    """
    if left == right:
        return False
    left_sequence = left[1]
    right_sequence = right[1]
    if left_sequence is None and right_sequence is None:
        return not guard_sets_are_exclusive(
            guard_facts_by_site.get(left, frozenset()),
            guard_facts_by_site.get(right, frozenset()),
        )
    if left_sequence is None or right_sequence is None:
        return True
    return left_sequence != right_sequence


def _ordered_site_keys(site_keys: Iterable[_SiteKey]) -> list[_SiteKey]:
    return sorted(
        site_keys,
        key=lambda key: (len(key[0]), tuple(identifier_key(segment) for segment in key[0]), key[1] or (), key[2]),
    )


def _conflicting_write_sites(
    actions: dict[_SiteKey, set[str]],
    guard_facts_by_site: dict[_SiteKey, frozenset[GuardConstraint]],
    write_symbols: dict[_SiteKey, set[tuple[str, ...]]],
) -> list[_SiteKey]:
    """The write sites that share a scan and a symbol with another write site.

    Sharing a group is not enough: a group may be held together by a
    whole-record read while its writes touch disjoint fields. The two writes
    must cover the same concrete symbol path, so one write can lose the other.
    """
    write_sites = [site_key for site_key, kinds in actions.items() if _WRITE in kinds]
    participating: set[_SiteKey] = set()
    for index, left in enumerate(write_sites):
        for right in write_sites[index + 1 :]:
            if not _write_symbols_overlap(write_symbols.get(left, set()), write_symbols.get(right, set())):
                continue
            if _sites_can_share_a_scan(left, right, guard_facts_by_site):
                participating.add(left)
                participating.add(right)
    return _ordered_site_keys(participating)


def collect_non_state_multi_site_issues(self: DataflowAnalyzer) -> None:
    """Append ``dataflow.non_state_multi_site`` issues for write conflicts."""
    accesses: list[_SiteAccess] = []
    _walk_root_scope(self, accesses)
    for moduletype in typedefs_to_walk_from_root(self.bp, self._iter_root_typedefs()):
        _walk_typedef(self, moduletype, accesses)

    for group in _group_site_accesses(accesses):
        decl_module_path = group.decl_module_path
        actions = group.actions
        sites = group.sites
        guard_facts_by_site = group.guard_facts_by_site()
        conflicting_sites = _conflicting_write_sites(actions, guard_facts_by_site, group.write_symbols)
        if len(conflicting_sites) < 2:
            continue

        summaries = [_format_site_summary(site_key, actions[site_key]) for site_key in conflicting_sites]
        display = group.display
        self._add_issue(
            kind="dataflow.non_state_multi_site",
            message=(
                f"Non-STATE variable {display!r} is written from multiple continuous "
                f"scan sites that can be active in the same scan: {'; '.join(summaries)}"
            ),
            module_path=list(decl_module_path),
            data={
                "symbol": display,
                "decl_module_path": list(decl_module_path),
                "continuous_sites": [
                    {
                        "module_path": list(site_key[0]),
                        "site": site_key[2],
                        "kinds": sorted(actions[site_key]),
                        "evidence_sites": sorted(site for site in sites[site_key] if site),
                    }
                    for site_key in conflicting_sites
                ],
                "site": ":".join([*conflicting_sites[0][0], conflicting_sites[0][2]]),
                "context": display,
            },
        )


def _format_site_summary(site_key: _SiteKey, kinds: set[str]) -> str:
    module_path, _sequence_key, site_label = site_key
    if len(module_path) == 1:
        location = module_path[0]
    elif module_path:
        location = ".".join(module_path[1:])
    else:
        location = ""
    return f"{location} [{site_label}] ({'/'.join(sorted(kinds))})"


def _walk_root_scope(self: DataflowAnalyzer, accesses: list[_SiteAccess]) -> None:
    bp = self.bp
    root_path = [bp.header.name]
    root_variables = list(bp.localvariables or [])
    context = self._build_scope_context(
        root_variables,
        param_mappings={},
        module_path=root_path,
        current_library=getattr(bp, "origin_lib", None),
        parent_context=None,
    )
    _walk_module_code(self, bp.modulecode, context, root_path, accesses)
    _walk_modules(self, bp.submodules or [], context, root_path, accesses)


def _walk_typedef(self: DataflowAnalyzer, moduletype: ModuleTypeDef, accesses: list[_SiteAccess]) -> None:
    bp = self.bp
    path = [bp.header.name, f"TypeDef:{moduletype.name}"]
    typedef_key = identifier_key(moduletype.name)
    self._active_typedefs.add(typedef_key)
    try:
        context, _state = self._build_typedef_seed(moduletype, path)
        _walk_module_code(self, moduletype.modulecode, context, path, accesses)
        _walk_modules(self, moduletype.submodules or [], context, path, accesses)
    finally:
        self._active_typedefs.discard(typedef_key)


def _walk_modules(
    self: DataflowAnalyzer,
    children: list[SingleModule | FrameModule | ModuleTypeInstance],
    parent_context: ScopeContext,
    parent_path: list[str],
    accesses: list[_SiteAccess],
) -> None:
    for child in children:
        child_path = [*parent_path, child.header.name]
        if isinstance(child, SingleModule):
            context = self._build_single_context(child, parent_context, child_path)
            _walk_module_code(self, child.modulecode, context, child_path, accesses)
            _walk_modules(self, child.submodules or [], context, child_path, accesses)
            continue
        if isinstance(child, FrameModule):
            context = self._build_frame_context(child, parent_context, child_path)
            _walk_module_code(self, child.modulecode, context, child_path, accesses)
            _walk_modules(self, child.submodules or [], context, child_path, accesses)
            continue
        _walk_moduletype_instance(self, child, parent_context, child_path, accesses)


def _walk_moduletype_instance(
    self: DataflowAnalyzer,
    instance: ModuleTypeInstance,
    parent_context: ScopeContext,
    child_path: list[str],
    accesses: list[_SiteAccess],
) -> None:
    try:
        moduletype = resolve_moduletype_def_strict(
            self.bp,
            instance.moduletype_name,
            current_library=parent_context.current_library,
            unavailable_libraries=getattr(self, "_unavailable_libraries", None) or set(),
        )
    except ValueError:
        return
    if not self._is_from_root_origin(
        getattr(moduletype, "origin_file", None),
        getattr(moduletype, "origin_lib", None),
    ):
        _record_dependency_mapping_accesses(self, instance, moduletype, parent_context, child_path, accesses)
        return
    typedef_key = identifier_key(moduletype.name)
    if typedef_key in self._active_typedefs:
        return
    self._active_typedefs.add(typedef_key)
    try:
        context = self._build_typedef_context(moduletype, instance, parent_context, child_path)
        _walk_module_code(self, moduletype.modulecode, context, child_path, accesses)
        _walk_modules(self, moduletype.submodules or [], context, child_path, accesses)
    finally:
        self._active_typedefs.discard(typedef_key)


def _record_dependency_mapping_accesses(
    self: DataflowAnalyzer,
    instance: ModuleTypeInstance,
    moduletype: ModuleTypeDef,
    parent_context: ScopeContext,
    child_path: list[str],
    accesses: list[_SiteAccess],
) -> None:
    """Record the mapped sources a dependency instance reads and writes.

    The dependency's own code is not walked, because its findings belong to the
    library it comes from. Its reads are visible at the instance on every scan.
    Its writes are recorded at the site the module type recorded, so a write
    inside one branch is not treated as if it ran every scan. A write whose
    site could not be bounded stays an unconditional ``INSTANCE`` site.
    """
    usage = dependency_parameter_usage(
        self.bp,
        moduletype,
        cache=self._dependency_usage_cache,
        shared_artifacts=self._shared_artifacts,
        unavailable_libraries=getattr(self, "_unavailable_libraries", None) or set(),
        analyzed_target_is_library=bool(self._analyzed_target_is_library),
    )
    for access in dependency_mapping_accesses(instance, usage):
        if access.is_write:
            continue
        _record_ref(
            self,
            VarRef(name=access.source_ref),
            _READ,
            parent_context,
            child_path,
            "INSTANCE",
            None,
            accesses,
            frozenset(),
        )
    for access in dependency_write_site_accesses(instance, usage, parent_context, child_path):
        _record_ref(
            self,
            VarRef(name=access.source_ref),
            _WRITE,
            parent_context,
            child_path,
            access.continuous_site,
            access.sequence_key,
            accesses,
            access.guard_facts,
        )


def _walk_module_code(
    self: DataflowAnalyzer,
    modulecode: ModuleCode | None,
    context: ScopeContext,
    module_path: list[str],
    accesses: list[_SiteAccess],
) -> None:
    if modulecode is None:
        return
    for equation in modulecode.equationblocks or []:
        label = f"EQ:{getattr(equation, 'name', '<unnamed>')}"
        for statement in equation.code or []:
            _record_statement(self, statement, context, module_path, label, None, accesses)
    for sequence_index, sequence in enumerate(modulecode.sequences or []):
        sequence_name = getattr(sequence, "name", "<unnamed>")
        sequence_key = (*module_path, f"SQ:{sequence_index}:{sequence_name}")
        _walk_sequence(self, sequence, context, module_path, sequence_key, accesses)


def _walk_sequence(
    self: DataflowAnalyzer,
    sequence: Sequence,
    context: ScopeContext,
    module_path: list[str],
    sequence_key: tuple[str, ...],
    accesses: list[_SiteAccess],
) -> None:
    _walk_sequence_nodes(self, sequence.code or [], context, module_path, sequence_key, accesses)


def _walk_sequence_nodes(
    self: DataflowAnalyzer,
    nodes: SequenceABC[object],
    context: ScopeContext,
    module_path: list[str],
    sequence_key: tuple[str, ...],
    accesses: list[_SiteAccess],
) -> None:
    for index, node in enumerate(nodes):
        if isinstance(node, SFCStep):
            _walk_step(
                self,
                node,
                context,
                module_path,
                sequence_key,
                accesses,
                direct_self_loop=_step_has_direct_self_loop(nodes, index),
            )
            continue
        if isinstance(node, SFCTransition):
            loop_step = _transition_loop_step_name(nodes, index)
            label = None if loop_step is None else f"STEP:{loop_step}:TRANS:{node.name or '<unnamed>'}"
            _record_expression(
                self,
                node.condition,
                context,
                module_path,
                label,
                sequence_key,
                accesses,
                frozenset(),
            )
            continue
        if isinstance(node, SFCAlternative):
            for branch in node.branches or []:
                _walk_sequence_nodes(self, branch or [], context, module_path, sequence_key, accesses)
            continue
        if isinstance(node, SFCParallel):
            # Branches of one parallel block run at the same time, so each gets
            # its own sequence key. Alternative branches, by contrast, keep the
            # key they share with their siblings and stay mutually exclusive.
            for branch_index, branch in enumerate(node.branches or []):
                branch_key = (*sequence_key, f"PAR:{index}:{branch_index}")
                _walk_sequence_nodes(self, branch or [], context, module_path, branch_key, accesses)
            continue
        if isinstance(node, SFCSubsequence | SFCTransitionSub):
            _walk_sequence_nodes(self, node.body or [], context, module_path, sequence_key, accesses)
            continue


def _walk_step(
    self: DataflowAnalyzer,
    step: SFCStep,
    context: ScopeContext,
    module_path: list[str],
    sequence_key: tuple[str, ...],
    accesses: list[_SiteAccess],
    *,
    direct_self_loop: bool,
) -> None:
    base = f"STEP:{step.name}"
    for phase, statements in (
        ("ENTER", step.code.enter or []),
        ("ACTIVE", step.code.active or []),
        ("EXIT", step.code.exit or []),
    ):
        label = f"{base}:{phase}" if (phase == "ACTIVE" or direct_self_loop) else None
        for statement in statements:
            _record_statement(self, statement, context, module_path, label, sequence_key, accesses)


def _step_has_direct_self_loop(nodes: SequenceABC[object], index: int) -> bool:
    """Whether an explicit ``SFCFork`` targets this step.

    A terminal step is not a loop: a transition with no fork ends the sequence
    and its ENTER/EXIT code runs once. Only a fork that names the step itself
    makes those phases continuous.
    """
    node = nodes[index]
    if not isinstance(node, SFCStep):
        return False
    step_key = identifier_key(node.name or "")
    if isinstance(node.fork, SFCFork) and any(identifier_key(target) == step_key for target in node.fork.targets):
        return True
    if index + 1 >= len(nodes):
        return False
    next_node = nodes[index + 1]
    if not isinstance(next_node, SFCTransition):
        return False
    if next_node.condition is False:
        return False
    if isinstance(next_node.fork, SFCFork):
        return any(identifier_key(target) == step_key for target in next_node.fork.targets)
    return False


def _transition_loop_step_name(nodes: SequenceABC[object], index: int) -> str | None:
    if index == 0 or not isinstance(nodes[index], SFCTransition):
        return None
    previous_node = nodes[index - 1]
    if not isinstance(previous_node, SFCStep):
        return None
    if not _step_has_direct_self_loop(nodes, index - 1):
        return None
    return previous_node.name


def _record_statement(
    self: DataflowAnalyzer,
    statement: object,
    context: ScopeContext,
    module_path: list[str],
    continuous_site: str | None,
    sequence_key: tuple[str, ...] | None,
    accesses: list[_SiteAccess],
    guard_facts: frozenset[GuardConstraint] = frozenset(),
) -> None:
    if isinstance(statement, IfStmt):
        for condition, branch_statements in statement.branches:
            _record_expression(
                self,
                condition,
                context,
                module_path,
                continuous_site,
                sequence_key,
                accesses,
                guard_facts,
            )
            branch_guard_facts = guard_facts | _condition_guard_facts(self, condition, context)
            for branch_statement in branch_statements:
                _record_statement(
                    self,
                    branch_statement,
                    context,
                    module_path,
                    continuous_site,
                    sequence_key,
                    accesses,
                    branch_guard_facts,
                )
        else_guard_facts = guard_facts
        for condition, _branch_statements in statement.branches:
            else_guard_facts |= _condition_guard_facts(self, condition, context, negated=True)
        for else_statement in statement.else_block or ():
            _record_statement(
                self,
                else_statement,
                context,
                module_path,
                continuous_site,
                sequence_key,
                accesses,
                else_guard_facts,
            )
        return

    if isinstance(statement, Assignment):
        _record_expression(
            self,
            statement.value,
            context,
            module_path,
            continuous_site,
            sequence_key,
            accesses,
            guard_facts,
        )
        _record_ref(
            self,
            statement.target,
            _WRITE,
            context,
            module_path,
            continuous_site,
            sequence_key,
            accesses,
            guard_facts,
        )
        return

    if isinstance(statement, FuncCallStmt):
        args = _sequence_as_list(statement.call.args)
        _record_call_arguments(
            self,
            statement.call.name,
            args,
            context,
            module_path,
            continuous_site,
            sequence_key,
            accesses,
            guard_facts,
        )
        return

    _record_expression(
        self,
        statement,
        context,
        module_path,
        continuous_site,
        sequence_key,
        accesses,
        guard_facts,
    )


def _condition_guard_facts(
    self: DataflowAnalyzer,
    condition: object,
    context: ScopeContext,
    *,
    negated: bool = False,
) -> frozenset[GuardConstraint]:
    """Return the simple facts the condition proves, or none when unknown."""

    def resolve_symbol(expr: object) -> tuple[str, ...] | None:
        resolved = self._resolve_ref(expr, context)
        return None if resolved is None else resolved.symbol_key

    return extract_guard_constraints(condition, resolve_symbol, negated=negated)


def _record_call_arguments(
    self: DataflowAnalyzer,
    function_name: str | None,
    args: list[Any],
    context: ScopeContext,
    module_path: list[str],
    continuous_site: str | None,
    sequence_key: tuple[str, ...] | None,
    accesses: list[_SiteAccess],
    guard_facts: frozenset[GuardConstraint],
) -> None:
    signature = resolve_call_signature(function_name)
    for index, argument in enumerate(args):
        parameter = signature.parameters[index] if signature is not None and index < len(signature.parameters) else None
        if parameter is None or parameter.is_input:
            _record_expression(
                self,
                argument,
                context,
                module_path,
                continuous_site,
                sequence_key,
                accesses,
                guard_facts,
            )
        if parameter is not None and parameter.is_output:
            _record_ref(
                self,
                argument,
                _WRITE,
                context,
                module_path,
                continuous_site,
                sequence_key,
                accesses,
                guard_facts,
            )


def _record_expression(
    self: DataflowAnalyzer,
    node: object,
    context: ScopeContext,
    module_path: list[str],
    continuous_site: str | None,
    sequence_key: tuple[str, ...] | None,
    accesses: list[_SiteAccess],
    guard_facts: frozenset[GuardConstraint],
) -> None:
    for event in walk(node, prune=lambda current: isinstance(current, FuncCall)):
        current = event.node
        if isinstance(current, FuncCall):
            _record_call_arguments(
                self,
                current.name,
                _sequence_as_list(current.args),
                context,
                module_path,
                continuous_site,
                sequence_key,
                accesses,
                guard_facts,
            )
            continue
        if isinstance(current, VarRef):
            _record_ref(
                self,
                current,
                _READ,
                context,
                module_path,
                continuous_site,
                sequence_key,
                accesses,
                guard_facts,
            )


def _record_ref(
    self: DataflowAnalyzer,
    ref: object,
    kind: str,
    context: ScopeContext,
    module_path: list[str],
    continuous_site: str | None,
    sequence_key: tuple[str, ...] | None,
    accesses: list[_SiteAccess],
    guard_facts: frozenset[GuardConstraint],
) -> None:
    resolved = self._resolve_ref(ref, context)
    if resolved is None:
        return
    decl_module_path = _decl_path_from_symbol_key(resolved.symbol_root_key)
    display_path = str(getattr(resolved, "base_display_name", "") or "")
    full_name = _ref_full_name(ref)
    if full_name is not None:
        variable, field_path, decl_path, _display = context.resolve_variable(full_name)
        if variable is not None:
            decl_module_path = tuple(decl_path)
            parts = [*decl_path, variable.name, *(segment for segment in field_path.split(".") if segment)]
            display_path = ".".join(parts)
    accesses.append(
        _SiteAccess(
            module_path=tuple(module_path),
            symbol_key=resolved.symbol_key,
            symbol_display=display_path,
            decl_module_path=decl_module_path,
            is_state_variable=bool(resolved.is_state_variable),
            continuous_site=continuous_site,
            kind=kind,
            site=continuous_site or "",
            sequence_key=sequence_key,
            guard_facts=guard_facts,
        )
    )


def _ref_full_name(ref: object) -> str | None:
    if isinstance(ref, VarRef):
        return ref.name
    return None


def _decl_path_from_symbol_key(symbol_root_key: tuple[str, ...]) -> tuple[str, ...]:
    return symbol_root_key[:-1]


__all__ = ["collect_non_state_multi_site_issues"]
