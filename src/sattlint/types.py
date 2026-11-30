"""Semantic string aliases for user-facing SattLint concepts."""

from __future__ import annotations

from typing import NewType

ProjectPath = NewType("ProjectPath", str)
ProjectPath.__doc__ = "Normalized project-relative or workspace source path string."

TargetName = NewType("TargetName", str)
TargetName.__doc__ = "Configured program or library target name."

VariableId = NewType("VariableId", str)
VariableId.__doc__ = "Stable variable identifier used in diagnostics and reports."

#: Any value that survives a JSON round trip. Decode once into this shape, then
#: narrow with ``isinstance`` or a ``TypeIs`` helper instead of reaching for Any.
type JsonValue = bool | int | float | str | list[JsonValue] | dict[str, JsonValue] | None

#: A JSON object whose keys are already strings.
type JsonObject = dict[str, JsonValue]

__all__ = ["JsonObject", "JsonValue", "ProjectPath", "TargetName", "VariableId"]
