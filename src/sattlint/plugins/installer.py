"""Install, update, and remove analyzer plugin distributions."""

from __future__ import annotations

import json
import queue
import re
import shutil
import subprocess
import tempfile
import threading
import tomllib
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlparse

from ..analyzers import plugin as plugin_api
from ..application.cancellation import process_group_spawn_kwargs, terminate_process_tree
from ..utils.decoding import as_mapping, as_sequence
from .environment import detect_environment, installed_requirements
from .inventory import redact_sensitive_text
from .models import (
    PluginEnvironment,
    PluginInstallRequest,
    PluginOperationResult,
    PluginSourceKind,
    ResolutionPreview,
)

_REQUIREMENT_NAME = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)")
_VERSION_PART = re.compile(r"\d+|[A-Za-z]+")
_UV_PLAN_LINE = re.compile(r"^\s*[+~]\s*(?P<name>[A-Za-z0-9_.-]+)(?:==(?P<version>\S+)| @ (?P<reference>\S+))")


class PluginOperationError(RuntimeError):
    """A plugin operation failed with actionable detail."""

    def __init__(self, message: str, *, cancelled: bool = False, output: str = "") -> None:
        super().__init__(message)
        self.cancelled = cancelled
        self.output = output


@dataclass(frozen=True, slots=True)
class ProcessResult:
    returncode: int
    output: str
    cancelled: bool = False


def requirement_distribution_name(requirement: str) -> str:
    """Extract the distribution name from a requirement string."""
    match = _REQUIREMENT_NAME.match(requirement)
    return "" if match is None else match.group(1)


def requirement_name_key(requirement: str) -> str:
    return plugin_api.normalize_distribution_name(requirement_distribution_name(requirement))


def _version_sort_key(version: str) -> tuple[tuple[int, int | str], ...]:
    parts: list[tuple[int, int | str]] = []
    for token in _VERSION_PART.findall(version):
        parts.append((0, int(token)) if token.isdigit() else (1, token.casefold()))
    return tuple(parts)


def compare_versions(left: str, right: str) -> int:
    """Return 1 when *left* is newer, -1 when older, and 0 when equal."""
    left_key = _version_sort_key(left)
    right_key = _version_sort_key(right)
    if left_key > right_key:
        return 1
    if left_key < right_key:
        return -1
    return 0


def sattlint_protected_distributions(
    requirements: Mapping[str, tuple[str, ...]] | None = None,
) -> frozenset[str]:
    """Canonical names of SattLint and its runtime dependency closure."""
    source = installed_requirements() if requirements is None else requirements
    pending = [plugin_api.normalize_distribution_name("sattlint")]
    protected: set[str] = set()
    while pending:
        key = pending.pop()
        if key in protected:
            continue
        protected.add(key)
        for requirement in source.get(key, ()):
            dependency = requirement_name_key(requirement)
            if dependency and dependency not in protected:
                pending.append(dependency)
    return frozenset(protected)


def _installed_versions() -> dict[str, str]:
    from importlib import metadata  # noqa: PLC0415 - keeps module import light

    versions: dict[str, str] = {}
    for distribution in metadata.distributions():
        name = plugin_api.normalize_distribution_name(str(distribution.metadata.get("Name") or ""))
        if name:
            versions[name] = str(distribution.version or "")
    return versions


def directory_distribution_name(source_dir: str | Path) -> str:
    """Read the distribution name from a project directory's pyproject.toml."""
    directory = Path(source_dir).expanduser()
    pyproject = directory / "pyproject.toml"
    try:
        data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    except (OSError, ValueError, tomllib.TOMLDecodeError) as exc:
        raise PluginOperationError(
            f"Project directory {directory.name!r} has no readable pyproject.toml: {type(exc).__name__}: {exc}"
        ) from exc
    project = data.get("project")
    if as_mapping(project):
        name = project.get("name")
        if isinstance(name, str) and name.strip():
            return name.strip()
    raise PluginOperationError(f"pyproject.toml in {directory.name!r} does not declare [project].name.")


def normalize_git_source(value: str) -> str | None:
    """Return a pip Git requirement for a Git URL, or ``None`` when it is not one."""
    text = value.strip()
    lowered = text.casefold()
    if lowered.startswith("git+"):
        return "git+" + text[4:]
    if lowered.startswith(("https://", "http://", "ssh://", "git://")):
        return f"git+{text}"
    if text.startswith("git@") and ":" in text and "://" not in text:
        host, _, path = text.partition(":")
        if host and path:
            return f"git+ssh://{host}/{path}"
    return None


def validate_install_request(kind: PluginSourceKind, value: str, *, editable: bool = False) -> PluginInstallRequest:
    """Validate a source request before any installer command is built."""
    text = value.strip()
    if not text:
        raise PluginOperationError("Enter a package, Git URL, wheel, or source directory.")
    if kind == "package-index":
        if text.startswith("-") or "\n" in text or "\r" in text:
            raise PluginOperationError("Enter a valid Python package requirement.")
        if editable:
            raise PluginOperationError("Editable installation applies only to a local source directory.")
        return PluginInstallRequest(kind=kind, value=text)
    if kind == "git":
        if editable:
            raise PluginOperationError("Editable installation applies only to a local source directory.")
        normalized = normalize_git_source(text)
        if normalized is None or "\n" in normalized or "\r" in normalized:
            raise PluginOperationError(
                "Enter a Git URL such as https://github.com/owner/repo or git+https://host/repo@tag."
            )
        return PluginInstallRequest(kind=kind, value=normalized)
    if kind == "wheel":
        path = Path(text).expanduser()
        if not path.is_file() or path.suffix.casefold() != ".whl":
            raise PluginOperationError(f"'{text}' is not an existing .whl file.")
        if editable:
            raise PluginOperationError("Editable installation applies only to a local source directory.")
        return PluginInstallRequest(kind=kind, value=str(path.resolve()))
    if kind == "local-directory":
        path = Path(text).expanduser()
        if not path.is_dir() or not (path / "pyproject.toml").is_file():
            raise PluginOperationError(f"'{text}' is not a Python source directory with pyproject.toml.")
        return PluginInstallRequest(kind=kind, value=str(path.resolve()), editable=editable)
    raise PluginOperationError(f"Unsupported plugin source kind {kind!r}.")


def _target_arguments(request: PluginInstallRequest) -> list[str]:
    if request.kind == "local-directory" and request.editable:
        return ["-e", request.value]
    return [request.value]


def _find_uv() -> str | None:
    return shutil.which("uv")


def _installer_argv(environment: PluginEnvironment, request: PluginInstallRequest) -> list[str]:
    uv = _find_uv()
    if uv is not None:
        return [uv, "pip", "install", "--python", environment.executable, *_target_arguments(request)]
    return [environment.executable, "-m", "pip", "install", "--disable-pip-version-check", *_target_arguments(request)]


def _uninstaller_argv(environment: PluginEnvironment, distribution_name: str) -> list[str]:
    uv = _find_uv()
    if uv is not None:
        return [uv, "pip", "uninstall", "--python", environment.executable, distribution_name]
    return [environment.executable, "-m", "pip", "uninstall", "--yes", distribution_name]


def _run_process_command(
    argv: Sequence[str],
    *,
    cancellation: threading.Event | None = None,
    emit: Callable[[str], None] | None = None,
) -> ProcessResult:
    """Run a package-manager command, streaming sanitized output."""
    try:
        process = subprocess.Popen(
            list(argv),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            **process_group_spawn_kwargs(),
        )
    except OSError as exc:
        return ProcessResult(127, redact_sensitive_text(str(exc)))
    lines: list[str] = []
    output_queue: queue.Queue[str | None] = queue.Queue()
    stdout = process.stdout

    def _read() -> None:
        if stdout is not None:
            for raw_line in stdout:
                output_queue.put(raw_line)
        output_queue.put(None)

    reader = threading.Thread(target=_read, daemon=True)
    reader.start()
    cancelled = False
    while True:
        if cancellation is not None and cancellation.is_set() and not cancelled:
            cancelled = True
            terminate_process_tree(process, force=True)
        try:
            item = output_queue.get(timeout=0.05)
        except queue.Empty:
            continue
        if item is None:
            break
        sanitized = redact_sensitive_text(item.rstrip("\r\n"))
        lines.append(sanitized)
        if emit is not None:
            emit(sanitized)
        if cancellation is not None and cancellation.is_set() and not cancelled:
            cancelled = True
            terminate_process_tree(process, force=True)
    if process.poll() is None:
        try:
            process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            terminate_process_tree(process, force=True)
            process.wait()
    return ProcessResult(
        returncode=process.returncode if process.returncode is not None else 1,
        output="\n".join(lines),
        cancelled=cancelled,
    )


def _entry_metadata(entry: object) -> tuple[str, str, tuple[str, ...]] | None:
    if not as_mapping(entry):
        return None
    metadata = entry.get("metadata")
    if not as_mapping(metadata):
        return None
    name = metadata.get("name")
    version = metadata.get("version")
    if not isinstance(name, str) or not name or not isinstance(version, str):
        return None
    requires_raw = metadata.get("requires_dist")
    requires = tuple(str(item) for item in requires_raw) if as_sequence(requires_raw) else ()
    return (name, version, requires)


def _source_reference_matches(request: PluginInstallRequest, reference: str) -> bool:
    """Whether an installer reference points at the requested source."""
    if not reference:
        return False
    ref_folded = reference.casefold()
    body = request.value
    if request.kind == "git":
        body = body.removeprefix("git+")
        at = body.rfind("@")
        if at > body.rfind("/"):
            body = body[:at]
        if ref_folded.startswith((body.casefold(), f"git+{body}".casefold())):
            return True
        if urlparse(body).scheme != "file":
            return False
        target_path = Path(unquote(urlparse(body).path))
    elif request.kind in {"local-directory", "wheel"}:
        target_path = Path(request.value)
    else:
        return False
    parsed = urlparse(reference)
    if parsed.scheme != "file":
        return False
    return Path(unquote(parsed.path)).resolve() == target_path.resolve()


def _target_name_from_report(
    entries: list[tuple[object, str, str, tuple[str, ...]]],
    request: PluginInstallRequest,
) -> str:
    for raw, name, _version, _requires in entries:
        if as_mapping(raw) and raw.get("requested") is True:
            return name
    if request.kind == "package-index":
        requested_name = requirement_distribution_name(request.value)
        requested_key = plugin_api.normalize_distribution_name(requested_name)
        for _raw, name, _version, _requires in entries:
            if plugin_api.normalize_distribution_name(name) == requested_key:
                return name
    else:
        for raw, name, _version, _requires in entries:
            download = raw.get("download_info") if as_mapping(raw) else None
            if not as_mapping(download):
                continue
            url = download.get("url")
            if isinstance(url, str) and _source_reference_matches(request, url):
                return name
    return entries[0][1]


def _build_preview(
    *,
    distribution: str,
    version: str,
    source: PluginInstallRequest,
    changes: Iterable[tuple[str, str]],
    required_dependencies: Iterable[str],
    satisfied_dependencies: Iterable[str],
    installed_versions: Mapping[str, str],
    protected_names: frozenset[str],
) -> ResolutionPreview:
    target_key = plugin_api.normalize_distribution_name(distribution)
    install: list[str] = []
    upgrade: list[str] = []
    downgrade: list[str] = []
    conflicts: list[str] = []
    blocked: list[str] = []
    if target_key in protected_names:
        blocked.append(f"Cannot install {distribution!r} because it would replace a SattLint runtime distribution.")
    for name, new_version in changes:
        key = plugin_api.normalize_distribution_name(name)
        current = installed_versions.get(key)
        if key in protected_names and key != target_key:
            current_text = current or "not installed"
            conflicts.append(f"{name}: {current_text} -> {new_version} (SattLint runtime dependency)")
            blocked.append(
                f"Installing this plugin would change protected dependency {name} from {current_text} to {new_version}."
            )
        if key == target_key:
            continue
        if current is None:
            install.append(f"{name}=={new_version}")
        elif current != new_version:
            comparison = compare_versions(new_version, current)
            change_text = f"{name}: {current} -> {new_version}"
            if comparison >= 0:
                upgrade.append(change_text)
            else:
                downgrade.append(change_text)
    return ResolutionPreview(
        distribution=distribution,
        version=version,
        source=source.as_source(),
        required_dependencies=tuple(dict.fromkeys(required_dependencies)),
        satisfied_dependencies=tuple(dict.fromkeys(satisfied_dependencies)),
        install=tuple(install),
        upgrade=tuple(upgrade),
        downgrade=tuple(downgrade),
        conflicts=tuple(dict.fromkeys(conflicts)),
        blocked_reasons=tuple(dict.fromkeys(blocked)),
    )


def build_preview_from_pip_report(
    report: object,
    request: PluginInstallRequest,
    *,
    installed_versions: Mapping[str, str] | None = None,
    protected_names: frozenset[str] | None = None,
) -> ResolutionPreview:
    """Build a resolution preview from a pip ``--report`` JSON document."""
    if not as_mapping(report):
        raise PluginOperationError("Installer returned an invalid dependency report.")
    install_raw = report.get("install")
    if not as_sequence(install_raw):
        raise PluginOperationError("Installer report contained no install plan.")
    entries: list[tuple[object, str, str, tuple[str, ...]]] = []
    for raw in install_raw:
        parsed = _entry_metadata(raw)
        if parsed is not None:
            name, version, requires = parsed
            entries.append((raw, name, version, requires))
    if not entries:
        raise PluginOperationError("Dependency resolution produced no installation plan.")
    target_name = _target_name_from_report(entries, request)
    target_key = plugin_api.normalize_distribution_name(target_name)
    target_requires: tuple[str, ...] = ()
    target_version = ""
    changes: list[tuple[str, str]] = []
    for _raw, name, version, requires in entries:
        if plugin_api.normalize_distribution_name(name) == target_key:
            target_requires = requires
            target_version = version
        changes.append((name, version))
    versions = _installed_versions() if installed_versions is None else installed_versions
    protected = sattlint_protected_distributions() if protected_names is None else protected_names
    proposed_keys = {plugin_api.normalize_distribution_name(name) for name, _version in changes}
    satisfied: list[str] = []
    for requirement in target_requires:
        dependency_key = requirement_name_key(requirement)
        if dependency_key in proposed_keys:
            continue
        current = versions.get(dependency_key)
        if current is not None:
            satisfied.append(f"{requirement_distribution_name(requirement)}=={current}")
    return _build_preview(
        distribution=target_name,
        version=target_version,
        source=request,
        changes=changes,
        required_dependencies=target_requires,
        satisfied_dependencies=satisfied,
        installed_versions=versions,
        protected_names=protected,
    )


def _uv_plan_entries(output: str) -> list[tuple[str, str, str]]:
    entries: list[tuple[str, str, str]] = []
    for line in output.splitlines():
        match = _UV_PLAN_LINE.match(line)
        if match is not None:
            entries.append(
                (
                    match.group("name"),
                    match.group("version") or "",
                    match.group("reference") or "",
                )
            )
    return entries


def _target_name_from_uv_entries(entries: list[tuple[str, str, str]], request: PluginInstallRequest) -> str:
    if request.kind == "package-index":
        requested = plugin_api.normalize_distribution_name(requirement_distribution_name(request.value))
        for name, _version, _reference in entries:
            if plugin_api.normalize_distribution_name(name) == requested:
                return name
        return entries[0][0]
    for name, _version, reference in entries:
        if reference and _source_reference_matches(request, reference):
            return name
    for name, _version, reference in entries:
        if reference:
            return name
    return entries[0][0]


def build_preview_from_uv_output(
    output: str,
    request: PluginInstallRequest,
    *,
    installed_versions: Mapping[str, str] | None = None,
    protected_names: frozenset[str] | None = None,
) -> ResolutionPreview:
    """Build a resolution preview from ``uv pip install --dry-run`` output."""
    entries = _uv_plan_entries(output)
    if not entries:
        raise PluginOperationError("Dependency resolution produced no installation plan.", output=output)
    target_name = _target_name_from_uv_entries(entries, request)
    target_key = plugin_api.normalize_distribution_name(target_name)
    target_version = next(
        version for name, version, _reference in entries if plugin_api.normalize_distribution_name(name) == target_key
    )
    changes = [(name, version) for name, version, _reference in entries]
    versions = _installed_versions() if installed_versions is None else installed_versions
    protected = sattlint_protected_distributions() if protected_names is None else protected_names
    return _build_preview(
        distribution=target_name,
        version=target_version,
        source=request,
        changes=changes,
        required_dependencies=(),
        satisfied_dependencies=(),
        installed_versions=versions,
        protected_names=protected,
    )


def _early_protected_preview(
    request: PluginInstallRequest,
    protected_names: frozenset[str],
) -> ResolutionPreview | None:
    if request.kind != "package-index":
        return None
    key = requirement_name_key(request.value)
    if key not in protected_names:
        return None
    name = requirement_distribution_name(request.value)
    return ResolutionPreview(
        distribution=name,
        version="",
        source=request.as_source(),
        blocked_reasons=(f"Cannot install {name!r} because it would replace a SattLint runtime distribution.",),
    )


def resolve_install(
    request: PluginInstallRequest,
    environment: PluginEnvironment | None = None,
    *,
    cancellation: threading.Event | None = None,
    emit: Callable[[str], None] | None = None,
) -> ResolutionPreview:
    """Resolve a source and report dependency changes without modifying the environment."""
    env = detect_environment() if environment is None else environment
    if not env.install_supported:
        return ResolutionPreview(
            distribution=request.value,
            version="",
            source=request.as_source(),
            blocked_reasons=(env.refusal_reason,),
        )
    protected = sattlint_protected_distributions()
    early = _early_protected_preview(request, protected)
    if early is not None:
        return early
    uv = _find_uv()
    if uv is not None:
        argv = [uv, "pip", "install", "--dry-run", "--python", env.executable, *_target_arguments(request)]
        result = _run_process_command(argv, cancellation=cancellation, emit=emit)
        if result.cancelled:
            raise PluginOperationError("Plugin resolution was cancelled.", cancelled=True, output=result.output)
        if result.returncode != 0:
            detail = result.output or f"Installer exited with {result.returncode}."
            raise PluginOperationError(f"Dependency resolution failed: {detail}", output=result.output)
        return build_preview_from_uv_output(result.output, request, protected_names=protected)
    with tempfile.TemporaryDirectory(prefix="sattlint-plugin-plan-") as temporary:
        report_path = Path(temporary) / "report.json"
        argv = [
            env.executable,
            "-m",
            "pip",
            "install",
            "--dry-run",
            "--disable-pip-version-check",
            "--report",
            str(report_path),
            *_target_arguments(request),
        ]
        result = _run_process_command(argv, cancellation=cancellation, emit=emit)
        if result.cancelled:
            raise PluginOperationError("Plugin resolution was cancelled.", cancelled=True, output=result.output)
        if result.returncode != 0:
            detail = result.output or f"Installer exited with {result.returncode}."
            raise PluginOperationError(f"Dependency resolution failed: {detail}", output=result.output)
        try:
            report: object = json.loads(report_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise PluginOperationError(f"Installer report could not be read: {type(exc).__name__}: {exc}") from exc
        return build_preview_from_pip_report(report, request, protected_names=protected)


def install_plugin(
    request: PluginInstallRequest,
    environment: PluginEnvironment | None = None,
    *,
    cancellation: threading.Event | None = None,
    emit: Callable[[str], None] | None = None,
) -> PluginOperationResult:
    """Install a validated plugin request into the active environment."""
    env = detect_environment() if environment is None else environment
    if not env.install_supported:
        return PluginOperationResult(ok=False, cancelled=False, output="", error=env.refusal_reason)
    protected = sattlint_protected_distributions()
    early = _early_protected_preview(request, protected)
    if early is not None:
        return PluginOperationResult(
            ok=False,
            cancelled=False,
            output="",
            error=early.blocked_reasons[0],
        )
    argv = _installer_argv(env, request)
    result = _run_process_command(argv, cancellation=cancellation, emit=emit)
    if result.cancelled:
        return PluginOperationResult(
            ok=False,
            cancelled=True,
            output=result.output,
            error="Installation was cancelled. Check the plugin list for any partial changes.",
            changed_environment=True,
        )
    if result.returncode != 0:
        return PluginOperationResult(
            ok=False,
            cancelled=False,
            output=result.output,
            error=result.output or f"Installer exited with {result.returncode}.",
            changed_environment=True,
        )
    return PluginOperationResult(ok=True, cancelled=False, output=result.output, changed_environment=True)


def reverse_dependencies(
    distribution_name: str,
    *,
    requirements: Mapping[str, tuple[str, ...]] | None = None,
) -> tuple[str, ...]:
    """Installed distributions that declare a dependency on *distribution_name*."""
    source = installed_requirements() if requirements is None else requirements
    target_key = plugin_api.normalize_distribution_name(distribution_name)
    dependents: set[str] = set()
    for distribution, declared in source.items():
        if distribution == target_key:
            continue
        for requirement in declared:
            if requirement_name_key(requirement) == target_key:
                dependents.add(distribution)
                break
    return tuple(sorted(dependents))


def remove_plugin(
    distribution_name: str,
    environment: PluginEnvironment | None = None,
    *,
    cancellation: threading.Event | None = None,
    emit: Callable[[str], None] | None = None,
    requirements: Mapping[str, tuple[str, ...]] | None = None,
) -> PluginOperationResult:
    """Uninstall one plugin distribution, refusing when another package depends on it."""
    env = detect_environment() if environment is None else environment
    if not env.install_supported:
        return PluginOperationResult(ok=False, cancelled=False, output="", error=env.refusal_reason)
    dependents = reverse_dependencies(distribution_name, requirements=requirements)
    if dependents:
        return PluginOperationResult(
            ok=False,
            cancelled=False,
            output="",
            error=(
                f"Cannot remove {distribution_name!r}: these installed distributions depend on it: "
                + ", ".join(dependents)
            ),
        )
    argv = _uninstaller_argv(env, distribution_name)
    result = _run_process_command(argv, cancellation=cancellation, emit=emit)
    if result.cancelled:
        return PluginOperationResult(
            ok=False,
            cancelled=True,
            output=result.output,
            error="Removal was cancelled. Check the plugin list for any partial changes.",
        )
    if result.returncode != 0:
        return PluginOperationResult(
            ok=False,
            cancelled=False,
            output=result.output,
            error=result.output or f"Uninstaller exited with {result.returncode}.",
        )
    return PluginOperationResult(ok=True, cancelled=False, output=result.output, changed_environment=True)


__all__ = [
    "PluginOperationError",
    "ProcessResult",
    "build_preview_from_pip_report",
    "build_preview_from_uv_output",
    "compare_versions",
    "directory_distribution_name",
    "install_plugin",
    "normalize_git_source",
    "remove_plugin",
    "requirement_distribution_name",
    "requirement_name_key",
    "resolve_install",
    "reverse_dependencies",
    "sattlint_protected_distributions",
    "validate_install_request",
]
