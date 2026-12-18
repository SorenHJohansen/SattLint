from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache

from sattlint.parser_api import Variable, parse_identifier_segments

from ..utils.casefolding import identifier_key


@lru_cache(maxsize=65536)
def _reference_segments(var_ref: str) -> tuple[str, ...]:
    """Return the non-empty spelling segments of a reference, parsed once.

    Every scope context resolves the same reference strings during a target
    traversal, so the parser's quoted-segment parsing result is reused across
    contexts instead of parsing the same spelling again in every scope.
    """
    return tuple(segment.spelling for segment in parse_identifier_segments(var_ref) if segment.spelling)


def _resolve_cache_factory() -> dict[str, tuple[Variable | None, str, list[str], list[str]]]:
    return {}


def _moduleparameter_keys_factory() -> frozenset[str]:
    return frozenset()


def _symbol_key_set_factory() -> set[tuple[str, ...]]:
    return set()


def nearest_declaration_cache_factory() -> dict[str, tuple[Variable, list[str], list[str]] | None]:
    return {}


def _module_path_prefix_matches(reference_segments: list[str], module_path: list[str]) -> bool:
    if len(reference_segments) <= len(module_path):
        return False
    return all(
        identifier_key(reference) == identifier_key(segment)
        for reference, segment in zip(reference_segments, module_path, strict=False)
    )


def find_nearest_declaration(
    context: ScopeContext,
    base_name: str,
) -> tuple[Variable, list[str], list[str]] | None:
    """Return the closest scope that declares ``base_name``, ignoring aliases.

    ``resolve_variable`` follows a parameter mapping to the variable the
    parameter aliases, which is what dataflow needs but skips the declarations
    in between. Walking the environments instead finds the declaration a
    reference actually names.
    """
    key = identifier_key(base_name)
    cache = context.nearest_declaration_cache
    if key in cache:
        return cache[key]

    current: ScopeContext | None = context
    result: tuple[Variable, list[str], list[str]] | None = None
    while current is not None:
        variable = current.env.get(key)
        if variable is not None:
            module_path = list(getattr(current, "module_path", []))
            display_path = list(getattr(current, "display_module_path", module_path))
            result = (variable, module_path, display_path)
            break
        current = getattr(current, "parent_context", None)
    cache[key] = result
    return result


@dataclass
class ScopeContext:
    """Tracks variable environment with field-aware parameter mappings."""

    env: dict[str, Variable]  # Direct variable declarations
    # param_name -> (source_var, field_prefix, source_decl_module_path, source_decl_display_path)
    param_mappings: dict[str, tuple[Variable, str, list[str], list[str]]]
    module_path: list[str]
    display_module_path: list[str]
    moduleparameter_keys: frozenset[str] = field(default_factory=_moduleparameter_keys_factory)
    current_library: str | None = None
    #: The unit whose code this scope belongs to, used to prefer same-file
    #: module-type definitions and to narrow by the unit's dependency sidecar.
    current_file: str | None = None
    parent_context: ScopeContext | None = None
    #: Symbols a direct child module can write through its parameter mappings.
    submodule_mapped_source_keys: set[tuple[str, ...]] = field(default_factory=_symbol_key_set_factory)
    _resolve_cache: dict[str, tuple[Variable | None, str, list[str], list[str]]] = field(
        default_factory=_resolve_cache_factory,
        init=False,
        repr=False,
    )
    #: Cached folded path tuple shared by access events in this scope.
    module_path_tuple: tuple[str, ...] = field(init=False, repr=False)
    display_module_path_tuple: tuple[str, ...] = field(init=False, repr=False)
    nearest_declaration_cache: dict[str, tuple[Variable, list[str], list[str]] | None] = field(
        default_factory=nearest_declaration_cache_factory,
        init=False,
        repr=False,
    )

    def __post_init__(self) -> None:
        self.module_path_tuple = tuple(self.module_path)
        self.display_module_path_tuple = tuple(self.display_module_path)

    def resolve_variable(self, var_ref: str) -> tuple[Variable | None, str, list[str], list[str]]:
        """
        Resolve a variable reference, reconstructing the full field path.

        Examples:
        - "signal.Comp_signal.value" with mapping (signal -> Dv.I.WT001)
          returns (Dv_variable, "I.WT001.Comp_signal.value")
        - "Dv.I.WT001.Comp_signal.value" in parent scope
          returns (Dv_variable, "I.WT001.Comp_signal.value")
        """
        cache_key = identifier_key(var_ref)
        cached = self._resolve_cache.get(cache_key)
        if cached is not None:
            return cached

        ref_segments = _reference_segments(var_ref)
        base = identifier_key(ref_segments[0]) if ref_segments else ""
        field_path = ".".join(ref_segments[1:])

        # Resolve parameter aliases first (field-aware).
        if base in self.param_mappings:
            source_var, prefix, source_decl_path, source_decl_display_path = self.param_mappings[base]
            # Rebuild the field path using the mapping prefix.
            if prefix and field_path:
                full_field_path = f"{prefix}.{field_path}"
            elif prefix:
                full_field_path = prefix
            else:
                full_field_path = field_path
            result = source_var, full_field_path, source_decl_path, source_decl_display_path
            self._resolve_cache[cache_key] = result
            return result

        # Fall back to variables declared in the current scope.
        var = self.env.get(base)
        if var:
            result = var, field_path, self.module_path, self.display_module_path
            self._resolve_cache[cache_key] = result
            return result

        # Allow absolute module-path references such as BasePicture.Parent.Child.Param
        # to resolve against the nearest matching ancestor scope.
        reference_segments = list(ref_segments)
        if len(reference_segments) > 1:
            ancestor: ScopeContext | None = self
            while ancestor is not None:
                if _module_path_prefix_matches(reference_segments, ancestor.module_path):
                    scoped_ref = ".".join(reference_segments[len(ancestor.module_path) :])
                    if identifier_key(scoped_ref) != cache_key:
                        result = ancestor.resolve_variable(scoped_ref)
                        if result[0] is not None:
                            self._resolve_cache[cache_key] = result
                            return result
                ancestor = ancestor.parent_context

        # Walk up to the parent scope if still unresolved.
        if self.parent_context:
            result = self.parent_context.resolve_variable(var_ref)
            self._resolve_cache[cache_key] = result
            return result

        result = None, field_path, self.module_path, self.display_module_path
        self._resolve_cache[cache_key] = result
        return result

    def nearest_declaration(self, base_name: str) -> tuple[Variable, list[str], list[str]] | None:
        """Return the closest scope that declares ``base_name``, ignoring aliases."""
        return find_nearest_declaration(self, base_name)

    def resolve_global_name(self, base_name: str) -> tuple[Variable | None, list[str], list[str]]:
        """Resolve a GLOBAL-mapped name by walking up scopes (env only).

        GLOBAL lookup ignores parameter mappings and searches localvariables
        and moduleparameters from the current scope up to BasePicture.
        """
        if not base_name:
            return None, self.module_path, self.display_module_path

        key = identifier_key(base_name)
        var = self.env.get(key)
        if var is not None:
            return var, self.module_path, self.display_module_path

        if self.parent_context:
            return self.parent_context.resolve_global_name(base_name)

        return None, self.module_path, self.display_module_path
