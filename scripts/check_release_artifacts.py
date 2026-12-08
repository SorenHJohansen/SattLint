"""Check the archives a release publishes.

The packaging job and the publish workflow both call this script, so the
archive that is installed and analyzed is the archive that is uploaded. It
checks two things:

* ``contents`` compares the package data in a built wheel and sdist with the
  expected set and refuses development trees that must not ship.
* ``install-smoke`` installs one archive into a fresh virtual environment,
  proves the installed package carries the repository's own assets byte for
  byte, and runs a real analysis of a generated project.

Usage::

    python scripts/check_release_artifacts.py contents dist
    python scripts/check_release_artifacts.py install-smoke dist/sattlint-*.whl
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from collections.abc import Mapping, Sequence
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SOURCE_ASSETS = ROOT / "src" / "sattlint" / "assets"
SOURCE_STYLESHEET = ROOT / "src" / "sattlint" / "ui" / "app_textual.tcss"
SOURCE_PACKAGE = ROOT / "src" / "sattlint"

#: Package data the wheel must carry, and the sdist must carry under ``src/``.
ASSET_MEMBERS = ("__init__.py", "sqhj")
STYLESHEET_MEMBERS = ("app_textual.tcss",)

#: Trees that belong to development and must never ship in either archive.
FORBIDDEN_PARTS = frozenset({"tests", "docs", "scripts", "bench", ".github"})

_VERSION_OUTPUT = re.compile(r"sattlint [0-9]{4}\.[0-9]+\.[0-9]+")

#: A small unit that parses in draft mode and produces at least one finding.
SMOKE_UNIT = """\"Syntax version 2.23, date: 2026-01-01-00:00:00.000 N\"
"Original file date: ---"
"Program date: 2026-01-01-00:00:00.000, name: Unit"
(* Release smoke unit. *)

BasePicture Invocation
   ( 0.0 , 0.0 , 0.0 , 1.0 , 1.0
    ) : MODULEDEFINITION DateCode_ 1

LOCALVARIABLES
   Count: integer := 0;

ModuleDef
ClippingBounds = ( -1.0 , -1.0 ) ( 1.0 , 1.0 )
ModuleCode
EQUATIONBLOCK Work COORD 0.0, 0.0 OBJSIZE 1.0, 1.0 :
   Count = Count + 1;
ENDDEF (*BasePicture*);
"""


class DistributionError(RuntimeError):
    """Raised when an archive does not match the release contract."""


def _fail(message: str) -> None:
    raise DistributionError(message)


def _single(directory: Path, pattern: str) -> Path:
    matches = sorted(directory.glob(pattern))
    if len(matches) != 1:
        _fail(f"expected exactly one {pattern} in {directory}, found {len(matches)}")
    return matches[0]


def _forbidden_members(names: Sequence[str]) -> list[str]:
    offenders = [name for name in names if FORBIDDEN_PARTS.intersection(name.split("/"))]
    offenders.extend(name for name in names if ".egg-info/" in name)
    return sorted(offenders)


def _check_common(names: Sequence[str], *, archive: str) -> None:
    if len(set(names)) != len(names):
        _fail(f"{archive} repeats an archive member")
    forbidden = _forbidden_members(names)
    if forbidden:
        _fail(f"{archive} carries development paths: {', '.join(forbidden[:5])}")
    caches = [name for name in names if "__pycache__/" in name or name.endswith(".pyc")]
    if caches:
        _fail(f"{archive} carries compiled caches: {', '.join(caches[:5])}")


def check_wheel(path: Path) -> None:
    """Require the exact package data and refuse development trees."""
    with zipfile.ZipFile(path) as archive:
        names = [name for name in archive.namelist() if not name.endswith("/")]

    _check_common(names, archive=path.name)
    assets = sorted(name for name in names if name.startswith("sattlint/assets/"))
    expected_assets = sorted(f"sattlint/assets/{member}" for member in ASSET_MEMBERS)
    if assets != expected_assets:
        _fail(f"{path.name} assets are {assets}, expected {expected_assets}")
    stylesheets = sorted(name for name in names if name.startswith("sattlint/ui/") and name.endswith(".tcss"))
    expected_stylesheets = sorted(f"sattlint/ui/{member}" for member in STYLESHEET_MEMBERS)
    if stylesheets != expected_stylesheets:
        _fail(f"{path.name} stylesheets are {stylesheets}, expected {expected_stylesheets}")
    for required in ("sattlint/__init__.py", "sattlint/__main__.py"):
        if required not in names:
            _fail(f"{path.name} is missing {required}")
    source_modules = {
        f"sattlint/{module.relative_to(SOURCE_PACKAGE).as_posix()}"
        for module in SOURCE_PACKAGE.rglob("*.py")
        if "__pycache__" not in module.parts
    }
    wheel_modules = {name for name in names if name.startswith("sattlint/") and name.endswith(".py")}
    if wheel_modules != source_modules:
        missing = sorted(source_modules - wheel_modules)
        stale = sorted(wheel_modules - source_modules)
        _fail(f"{path.name} module set differs from src/sattlint; missing={missing[:5]}, stale={stale[:5]}")
    if not any(name.endswith(".dist-info/METADATA") for name in names):
        _fail(f"{path.name} has no distribution metadata")


def check_sdist(path: Path) -> None:
    """Require the exact package data and refuse development trees."""
    with tarfile.open(path) as archive:
        names = [member.name for member in archive.getmembers() if member.isfile()]
    if not names:
        _fail(f"{path.name} is empty")

    roots = {name.split("/", 1)[0] for name in names}
    if len(roots) != 1:
        _fail(f"{path.name} has {len(roots)} top-level directories, expected one")
    root = roots.pop()
    if not root.startswith("sattlint-"):
        _fail(f"{path.name} has an unexpected top-level directory {root!r}")
    relative = sorted(name.split("/", 1)[1] for name in names if "/" in name)

    # ``SOURCES.txt`` is the one egg-info member setuptools appends after the
    # manifest is applied; nothing else from the generated tree ships.
    without_egg_info = [name for name in relative if ".egg-info/" not in name]
    _check_common(without_egg_info, archive=path.name)
    egg_info = [name for name in relative if ".egg-info/" in name and not name.endswith("/SOURCES.txt")]
    if egg_info:
        _fail(f"{path.name} carries generated egg-info: {', '.join(egg_info[:5])}")

    assets = sorted(name for name in relative if name.startswith("src/sattlint/assets/"))
    expected_assets = sorted(f"src/sattlint/assets/{member}" for member in ASSET_MEMBERS)
    if assets != expected_assets:
        _fail(f"{path.name} assets are {assets}, expected {expected_assets}")
    stylesheets = sorted(name for name in relative if name.startswith("src/sattlint/ui/") and name.endswith(".tcss"))
    expected_stylesheets = sorted(f"src/sattlint/ui/{member}" for member in STYLESHEET_MEMBERS)
    if stylesheets != expected_stylesheets:
        _fail(f"{path.name} stylesheets are {stylesheets}, expected {expected_stylesheets}")
    for required in ("PKG-INFO", "pyproject.toml", "README.md", "LICENSE", "CHANGELOG.md"):
        if required not in relative:
            _fail(f"{path.name} is missing {required}")


def check_contents(directory: Path) -> None:
    """Check the wheel and the sdist a build produced."""
    check_wheel(_single(directory, "*.whl"))
    check_sdist(_single(directory, "*.tar.gz"))
    print(f"distribution contents OK in {directory}")


def _run(command: Sequence[str], *, cwd: Path | None = None, env: Mapping[str, str] | None = None) -> str:
    completed = subprocess.run(
        list(command),
        cwd=cwd,
        env=None if env is None else dict(env),
        capture_output=True,
        text=True,
        check=False,
    )
    if completed.returncode != 0:
        tail = "\n".join((completed.stderr or completed.stdout).strip().splitlines()[-8:])
        rendered = " ".join(part if len(part) <= 80 else f"{part[:77]}..." for part in command)
        _fail(f"{rendered} exited {completed.returncode}:\n{tail}")
    return completed.stdout


def _venv_bin(venv: Path, name: str) -> Path:
    directory = venv / ("Scripts" if os.name == "nt" else "bin")
    return directory / (f"{name}.exe" if os.name == "nt" else name)


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _expected_asset_hashes() -> list[tuple[str, str]]:
    pairs = [(f"assets/{name}", _sha256(SOURCE_ASSETS / name)) for name in ASSET_MEMBERS]
    pairs.extend((f"ui/{name}", _sha256(SOURCE_STYLESHEET)) for name in STYLESHEET_MEMBERS)
    return pairs


def _check_installed_assets(python: Path) -> None:
    pairs = _expected_asset_hashes()
    script = (
        "import hashlib, sys\n"
        "from importlib.resources import files\n"
        "for name, expected in zip(sys.argv[1::2], sys.argv[2::2]):\n"
        "    actual = hashlib.sha256(files('sattlint').joinpath(name).read_bytes()).hexdigest()\n"
        "    if actual != expected:\n"
        "        raise SystemExit(f'{name} differs: {actual} != {expected}')\n"
    )
    arguments = [item for pair in pairs for item in pair]
    _run([str(python), "-c", script, *arguments])


def _write_project(project: Path) -> None:
    project.mkdir(parents=True, exist_ok=True)
    (project / "Unit.s").write_text(SMOKE_UNIT, encoding="utf-8", newline="\n")


def _configure_project(project_file: Path) -> None:
    text = project_file.read_text(encoding="utf-8")
    replacements = {
        "analyzed_programs_and_libraries = []": 'analyzed_programs_and_libraries = ["Unit"]',
        "analyzers = []": 'analyzers = ["variables"]',
    }
    for old, new in replacements.items():
        if old not in text:
            _fail(f"project init did not write {old!r} to {project_file}")
        text = text.replace(old, new, 1)
    if 'mode = "draft"' not in text:
        _fail(f"project init did not choose draft mode in {project_file}")
    project_file.write_text(text, encoding="utf-8", newline="\n")


def _smoke_project(python: Path, sattlint: Path, root: Path, env: Mapping[str, str]) -> None:
    project = root / "project"
    _write_project(project)
    _run([str(sattlint), "project", "init", str(project), "--quiet"], cwd=project, env=env)
    _configure_project(project / ".slproj")

    completed = subprocess.run(
        [
            str(python),
            "-m",
            "sattlint",
            "analyze",
            "--project",
            str(project / ".slproj"),
            "--format",
            "json",
            "--no-cache",
            "--no-save",
            "--quiet",
        ],
        cwd=project,
        env=dict(env),
        capture_output=True,
        text=True,
        check=False,
    )
    if completed.returncode not in (0, 1):
        tail = "\n".join((completed.stderr or completed.stdout).strip().splitlines()[-8:])
        _fail(f"analysis smoke exited {completed.returncode}, expected 0 or 1:\n{tail}")
    try:
        document = json.loads(completed.stdout)
    except json.JSONDecodeError as error:
        raise DistributionError(f"analysis smoke did not print JSON: {error}") from error
    if not isinstance(document, Mapping) or document.get("command") != "analyze":
        _fail(f"analysis smoke printed an unexpected document: {document!r}")
    summary = document.get("summary")
    if not isinstance(summary, Mapping) or summary.get("targets") != 1:
        _fail(f"analysis smoke analyzed {summary!r}, expected one target")
    failures = document.get("failures")
    if failures:
        _fail(f"analysis smoke reported failures: {failures!r}")


def install_smoke(artifact: Path) -> None:
    """Install one archive and prove the installed tool runs a real analysis."""
    if artifact.suffix not in {".whl", ".gz"}:
        _fail(f"unsupported artifact {artifact}")

    with tempfile.TemporaryDirectory(prefix="sattlint-artifact-") as temporary:
        root = Path(temporary)
        venv = root / "venv"
        _run([sys.executable, "-m", "venv", str(venv)])
        python = _venv_bin(venv, "python")
        _run([str(python), "-m", "pip", "install", "--disable-pip-version-check", str(artifact)])

        version = _run([str(python), "-m", "sattlint", "--version"]).strip()
        if _VERSION_OUTPUT.fullmatch(version) is None:
            _fail(f"unexpected version output from {artifact.name}: {version!r}")
        _run([str(_venv_bin(venv, "sattlint")), "--help"])
        _check_installed_assets(python)

        env = os.environ.copy()
        env["HOME"] = str(root / "home")
        env["XDG_CACHE_HOME"] = str(root / "cache")
        env["XDG_CONFIG_HOME"] = str(root / "config")
        env["NO_COLOR"] = "1"
        _smoke_project(python, _venv_bin(venv, "sattlint"), root, env)

    print(f"installed analysis smoke OK for {artifact.name}")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subcommands = parser.add_subparsers(dest="command", required=True)
    contents = subcommands.add_parser("contents", help="check the wheel and sdist member sets")
    contents.add_argument("directory", type=Path, help="directory holding exactly one wheel and one sdist")
    smoke = subcommands.add_parser("install-smoke", help="install one archive and analyze a generated project")
    smoke.add_argument("artifact", type=Path, help="wheel or sdist to install")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        if args.command == "contents":
            check_contents(args.directory)
        else:
            install_smoke(args.artifact)
    except DistributionError as error:
        print(f"::error::{error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
