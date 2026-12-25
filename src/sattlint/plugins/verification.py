"""Verify an installed plugin distribution in a short-lived subprocess."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Sequence
from importlib.metadata import EntryPoint, entry_points

from ..analyzers import plugin as plugin_api
from ..utils.decoding import as_mapping, as_sequence
from .inventory import redact_sensitive_text
from .models import PluginAnalyzerInfo, PluginVerificationResult


def _analyzer_to_dict(analyzer: PluginAnalyzerInfo) -> dict[str, object]:
    return {
        "key": analyzer.key,
        "name": analyzer.name,
        "category": analyzer.category,
        "description": analyzer.description,
        "scope": analyzer.scope,
        "version": analyzer.version,
        "settings_namespaces": list(analyzer.settings_namespaces),
        "slow": analyzer.slow,
    }


def _text_value(value: object) -> str:
    return value if isinstance(value, str) else ""


def _analyzer_from_mapping(raw: object) -> PluginAnalyzerInfo | None:
    if not as_mapping(raw):
        return None
    key = raw.get("key")
    name = raw.get("name")
    if not isinstance(key, str) or not key or not isinstance(name, str):
        return None
    namespaces_raw = raw.get("settings_namespaces")
    namespaces: tuple[str, ...] = ()
    if as_sequence(namespaces_raw):
        namespaces = tuple(item for item in namespaces_raw if isinstance(item, str) and item)
    return PluginAnalyzerInfo(
        key=key,
        name=name,
        category=_text_value(raw.get("category")) or "correctness",
        description=_text_value(raw.get("description")),
        scope=_text_value(raw.get("scope")) or "per-target",
        version=_text_value(raw.get("version")),
        settings_namespaces=namespaces,
        slow=raw.get("slow") is True,
    )


def _verification_payload(result: PluginVerificationResult) -> str:
    return json.dumps(
        {
            "ok": result.ok,
            "analyzers": [_analyzer_to_dict(analyzer) for analyzer in result.analyzers],
            "errors": list(result.errors),
        },
        sort_keys=True,
    )


def parse_verification_output(stdout: str, *, stderr: str = "") -> PluginVerificationResult:
    """Decode the JSON verification payload from child stdout."""
    decoded: object = None
    for line in reversed(stdout.splitlines()):
        stripped = line.strip()
        if not stripped.startswith("{"):
            continue
        try:
            decoded = json.loads(stripped)
        except ValueError:
            decoded = None
            continue
        break
    if not as_mapping(decoded):
        detail = redact_sensitive_text(stderr.strip() or stdout.strip() or "verification produced no output")
        return PluginVerificationResult(ok=False, errors=(f"Plugin verification failed: {detail}",), output=detail)
    analyzers_raw = decoded.get("analyzers")
    analyzers: list[PluginAnalyzerInfo] = []
    if as_sequence(analyzers_raw):
        for item in analyzers_raw:
            parsed = _analyzer_from_mapping(item)
            if parsed is not None:
                analyzers.append(parsed)
    errors_raw = decoded.get("errors")
    errors: list[str] = []
    if as_sequence(errors_raw):
        errors = [str(item) for item in errors_raw if str(item).strip()]
    ok = decoded.get("ok") is True and not errors
    return PluginVerificationResult(
        ok=ok,
        analyzers=tuple(analyzers),
        errors=tuple(errors),
        output=redact_sensitive_text(stdout + stderr),
    )


def verify_distribution_in_process(
    distribution_name: str,
    *,
    discovered_entry_points: Sequence[EntryPoint] | None = None,
) -> PluginVerificationResult:
    """Load one distribution's entry points and report its analyzer metadata."""
    target_key = plugin_api.normalize_distribution_name(distribution_name)
    plugin_api.clear_registered_plugin_analyzers()
    try:
        entries = (
            tuple(discovered_entry_points)
            if discovered_entry_points is not None
            else tuple(entry_points(group=plugin_api.ANALYZER_ENTRY_POINT_GROUP))
        )
    except Exception as exc:  # noqa: BLE001 - report discovery failures in the verification payload
        return PluginVerificationResult(ok=False, errors=(f"Could not read entry points: {type(exc).__name__}: {exc}",))
    matching = tuple(entry for entry in entries if plugin_api.entry_point_distribution_key(entry) == target_key)
    if not matching:
        return PluginVerificationResult(
            ok=False,
            errors=(
                f"No {plugin_api.ANALYZER_ENTRY_POINT_GROUP} entry points found for distribution {distribution_name!r}.",
            ),
        )
    analyzers = plugin_api.load_plugin_entry_points(matching)
    snapshot = plugin_api.peek_plugin_runtime_snapshot()
    contributed = tuple(
        PluginAnalyzerInfo(
            key=spec.key,
            name=spec.name,
            category=spec.category,
            description=spec.description,
            scope=spec.scope,
            version=spec.version,
            settings_namespaces=spec.settings_namespaces,
            slow=spec.slow,
        )
        for spec in analyzers
        if spec.plugin is not None and spec.plugin.distribution_key == target_key
    )
    errors = tuple(
        f"{failure.entry_point_name}: {failure.message}"
        for failure in snapshot.failures
        if failure.distribution_key == target_key
    )
    return PluginVerificationResult(ok=not errors, analyzers=contributed, errors=errors)


def verify_installed_distribution(distribution_name: str, *, executable: str | None = None) -> PluginVerificationResult:
    """Run entry-point verification for one distribution in a child process."""
    command = [
        sys.executable if executable is None else executable,
        "-P",
        "-m",
        "sattlint.plugins.verification",
        distribution_name,
    ]
    environment = {
        **os.environ,
        "PYTHONUTF8": "1",
        "PYTHONIOENCODING": "utf-8",
        "PYTHONSAFEPATH": "1",
    }
    try:
        completed = subprocess.run(
            command,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=environment,
            check=False,
            timeout=120,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return PluginVerificationResult(
            ok=False,
            errors=(f"Plugin verification could not run: {type(exc).__name__}: {redact_sensitive_text(str(exc))}",),
        )
    return parse_verification_output(completed.stdout, stderr=completed.stderr)


def main(argv: Sequence[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    if len(arguments) != 1:
        print(_verification_payload(PluginVerificationResult(ok=False, errors=("Usage: verification DISTRIBUTION",))))
        return 1
    result = verify_distribution_in_process(arguments[0])
    print(_verification_payload(result))
    return 0 if result.ok else 1


if __name__ == "__main__":  # pragma: no cover - module execution entry point
    raise SystemExit(main())


__all__ = [
    "main",
    "parse_verification_output",
    "verify_distribution_in_process",
    "verify_installed_distribution",
]
