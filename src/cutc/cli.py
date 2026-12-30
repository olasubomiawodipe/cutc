"""Command-line entry point and Phase 1A preflight.

Preflight is read-only: it inspects metadata, the filesystem and ``-version`` output.
It never installs, downloads, infers or touches the network. Diagnostics report
exception type names only, because messages and subprocess output can carry secrets.
"""

import argparse
import importlib
import importlib.metadata
import os
import re
import shutil
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from enum import StrEnum
from functools import partial
from pathlib import Path
from typing import Any

SUPPORTED_PYTHON = (3, 12)
REQUIRED_PACKAGES = ("pydantic", "opentimelineio", "packaging")
MEDIA_TOOLS = ("ffmpeg", "ffprobe")
FUTURE_PACKAGES = (("WhisperX", "whisperx"), ("pyannote.audio", "pyannote.audio"))
DEFAULT_EDITORIAL_CLI = "codex"
EDITORIAL_CLI_VARIABLE = "CUTC_EDITORIAL_CLI"
DIARIZATION_CACHE_NAME = "models--pyannote--speaker-diarization-community-1"
HF_TOKEN_VARIABLES = ("HF_TOKEN", "HUGGING_FACE_HUB_TOKEN")
SECRET_NAME = re.compile(r"TOKEN|SECRET|PASSWORD|API_?KEY", re.IGNORECASE)
TOOL_TIMEOUT_SECONDS = 10.0


class Status(StrEnum):
    OK = "ok"
    FAIL = "FAIL"
    WARN = "warn"
    OFF = "off"


@dataclass(frozen=True)
class Check:
    name: str
    status: Status
    detail: str
    required: bool


@dataclass(frozen=True)
class Report:
    checks: tuple[Check, ...]

    @property
    def ok(self) -> bool:
        return not any(c.required and c.status is Status.FAIL for c in self.checks)


Runner = Callable[[Sequence[str], Mapping[str, str], float], "subprocess.CompletedProcess[bytes]"]


def _run(
    argv: Sequence[str], env: Mapping[str, str], timeout: float
) -> "subprocess.CompletedProcess[bytes]":
    return subprocess.run(
        list(argv),
        env=dict(env),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        timeout=timeout,
        check=False,
    )


def _package_version(name: str) -> str | None:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return None


def _requirements() -> Sequence[str]:
    return importlib.metadata.requires("cutc") or []


@dataclass(frozen=True)
class Environment:
    """Everything preflight observes, injectable for tests."""

    python_version: tuple[int, int, int]
    env: Mapping[str, str] = field(repr=False)
    home: Path
    which: Callable[[str], str | None]
    run: Runner
    package_version: Callable[[str], str | None]
    requirements: Callable[[], Sequence[str]]
    import_module: Callable[[str], Any]

    @classmethod
    def system(cls) -> "Environment":
        return cls(
            python_version=sys.version_info[:3],
            env=os.environ,
            home=Path.home(),
            which=shutil.which,
            run=_run,
            package_version=_package_version,
            requirements=_requirements,
            import_module=importlib.import_module,
        )


def _required(name: str, ok: bool, detail: str) -> Check:
    return Check(name, Status.OK if ok else Status.FAIL, detail, required=True)


def _optional(name: str, status: Status, detail: str) -> Check:
    return Check(name, status, detail, required=False)


def _check_python(environment: Environment) -> Check:
    found = ".".join(str(part) for part in environment.python_version)
    wanted = ".".join(str(part) for part in SUPPORTED_PYTHON)
    if environment.python_version[:2] == SUPPORTED_PYTHON:
        return _required("Python", True, found)
    return _required("Python", False, f"{found} is unsupported; install Python {wanted}")


def _check_package(environment: Environment, name: str) -> Check:
    reinstall = "run `python -m pip install -e .`"
    installed = environment.package_version(name)
    if installed is None:
        return _required(name, False, f"not installed; {reinstall}")
    try:
        # Imported lazily so that a broken `packaging` is reported rather than crashing.
        requirement_type = environment.import_module("packaging.requirements").Requirement
        declared = [requirement_type(text) for text in environment.requirements()]
    except importlib.metadata.PackageNotFoundError:
        return _required(name, False, f"cannot read cutc's declared constraints; {reinstall}")
    except Exception as error:
        return _required(
            name, False, f"cannot validate version ({type(error).__name__}); {reinstall}"
        )
    specifier = next(
        (r.specifier for r in declared if r.name.lower() == name and r.marker is None), None
    )
    if specifier is None:
        return _required(name, False, f"no declared constraint for {name}; {reinstall}")
    if not specifier.contains(installed):
        return _required(name, False, f"{installed} does not satisfy {specifier}; {reinstall}")
    if name != "opentimelineio":  # OTIO has its own functional check.
        try:
            environment.import_module(name)
        except Exception as error:
            return _required(name, False, f"import failed ({type(error).__name__}); {reinstall}")
    return _required(name, True, f"{installed} ({specifier})")


def _check_metadata(environment: Environment) -> Check:
    try:
        environment.requirements()
    except importlib.metadata.PackageNotFoundError:
        return _required("cutc metadata", False, "cutc is not installed; run `pip install -e .`")
    return _required("cutc metadata", True, "declared dependency constraints readable")


def _check_otio(environment: Environment) -> Check:
    name = "OTIO adapter"
    try:
        otio = environment.import_module("opentimelineio")
        if "otio_json" not in otio.adapters.available_adapter_names():
            return _required(name, False, "native .otio adapter unavailable; reinstall OTIO")
        text = otio.adapters.write_to_string(
            otio.schema.Timeline(name="doctor"), adapter_name="otio_json"
        )
        if otio.adapters.read_from_string(text, adapter_name="otio_json").name != "doctor":
            return _required(name, False, ".otio round trip altered the timeline; reinstall OTIO")
    except Exception as error:
        return _required(
            name, False, f"OpenTimelineIO is not functional ({type(error).__name__}); reinstall it"
        )
    return _required(name, True, "native .otio round trip succeeded")


def _check_media_tool(environment: Environment, tool: str) -> Check:
    path = environment.which(tool)
    if path is None:
        return _required(tool, False, "not found on PATH; install FFmpeg")
    # Version probes need no credentials, and FFREPORT would make FFmpeg write a log file.
    child_env = {
        key: value
        for key, value in environment.env.items()
        if key != "FFREPORT" and not SECRET_NAME.search(key)
    }
    try:
        result = environment.run([path, "-version"], child_env, TOOL_TIMEOUT_SECONDS)
    except subprocess.TimeoutExpired:
        return _required(tool, False, f"`-version` timed out after {TOOL_TIMEOUT_SECONDS:g}s")
    except OSError as error:
        return _required(tool, False, f"could not be executed ({type(error).__name__})")
    if result.returncode != 0:
        return _required(tool, False, f"`-version` failed with exit status {result.returncode}")
    first_line = result.stdout.decode("utf-8", errors="replace").partition("\n")[0]
    match = re.match(rf"{tool} version ([A-Za-z0-9.+_~:-]{{1,80}})(?:\s|$)", first_line)
    if match is None or not any(c.isdigit() for c in match[1]):
        return _required(tool, False, "unrecognized version output; reinstall FFmpeg")
    return _required(tool, True, f"version {match[1]}")


def _check_future_package(environment: Environment, label: str, package: str) -> Check:
    installed = environment.package_version(package)
    if installed is None:
        return _optional(
            label, Status.WARN, "not installed; needed for transcription (later phase)"
        )
    return _optional(label, Status.OK, f"{installed} installed (not exercised in Phase 1A)")


def _editorial_cli(environment: Environment) -> str:
    return environment.env.get(EDITORIAL_CLI_VARIABLE, "").strip() or DEFAULT_EDITORIAL_CLI


def _check_editorial(environment: Environment, cli: str) -> Check:
    name = f"Editorial CLI ({cli})"
    if environment.which(cli) is None:
        return _optional(name, Status.WARN, "not found on PATH; needed for editing (later phase)")
    return _optional(name, Status.OK, "found on PATH (not exercised in Phase 1A)")


def _expand(environment: Environment, value: str) -> Path:
    if value == "~" or value.startswith("~/"):
        return environment.home / value[2:]
    return Path(value)


def _huggingface_home(environment: Environment) -> Path:
    if configured := environment.env.get("HF_HOME"):
        return _expand(environment, configured)
    cache = environment.env.get("XDG_CACHE_HOME")
    return (_expand(environment, cache) if cache else environment.home / ".cache") / "huggingface"


def _diarization_model_cached(environment: Environment) -> bool:
    configured = environment.env.get("HF_HUB_CACHE")
    hub = _expand(environment, configured) if configured else _huggingface_home(environment) / "hub"
    return any((hub / DIARIZATION_CACHE_NAME / "snapshots").glob("*/config.yaml"))


def _check_gated_credentials(environment: Environment) -> Check:
    name = "HF_TOKEN"
    if environment.package_version("pyannote.audio") is None:
        return _optional(name, Status.OFF, "not checked; pyannote.audio is not installed")
    if _diarization_model_cached(environment):
        return _optional(name, Status.OFF, "not needed; cached diarization model snapshot found")
    token_file = environment.env.get("HF_TOKEN_PATH")
    token_path = (
        _expand(environment, token_file) if token_file else _huggingface_home(environment) / "token"
    )
    if any(environment.env.get(v, "").strip() for v in HF_TOKEN_VARIABLES) or token_path.is_file():
        return _optional(name, Status.OK, "token present; authorization not verified")
    return _optional(
        name,
        Status.WARN,
        "no token and no cached model; set HF_TOKEN before first diarization model download",
    )


def _check_vision(environment: Environment, requested: bool) -> Check:
    name = "Gemini vision"
    if not requested:
        return _optional(name, Status.OFF, "not requested; use --with-vision to check")
    if not environment.env.get("GEMINI_API_KEY", "").strip():
        return _required(name, False, "GEMINI_API_KEY is not set")
    return _required(name, True, "GEMINI_API_KEY present; authorization not verified")


def _guard(name: str, required: bool, check: Callable[[], Check]) -> Check:
    try:
        return check()
    except Exception as error:
        status = Status.FAIL if required else Status.WARN
        return Check(name, status, f"check failed ({type(error).__name__})", required)


def _redact(text: str, env: Mapping[str, str]) -> str:
    # Defence in depth: no check interpolates credentials, but external version strings
    # are untrusted. Very short values are skipped to avoid mangling ordinary text.
    secrets = sorted(
        (v.strip() for k, v in env.items() if SECRET_NAME.search(k) and len(v.strip()) >= 6),
        key=len,
        reverse=True,
    )
    for secret in secrets:
        text = text.replace(secret, "[redacted]")
    return text


def run_doctor(environment: Environment, *, with_vision: bool = False) -> Report:
    checks = [
        _guard("Python", True, lambda: _check_python(environment)),
        _guard("cutc metadata", True, lambda: _check_metadata(environment)),
    ]
    for name in REQUIRED_PACKAGES:
        checks.append(_guard(name, True, partial(_check_package, environment, name)))
    checks.append(_guard("OTIO adapter", True, partial(_check_otio, environment)))
    for tool in MEDIA_TOOLS:
        checks.append(_guard(tool, True, partial(_check_media_tool, environment, tool)))
    vision = partial(_check_vision, environment, with_vision)
    checks.append(_guard("Gemini vision", with_vision, vision))
    for label, package in FUTURE_PACKAGES:
        future = partial(_check_future_package, environment, label, package)
        checks.append(_guard(label, False, future))
    cli = _editorial_cli(environment)
    editorial = partial(_check_editorial, environment, cli)
    checks.append(_guard(f"Editorial CLI ({cli})", False, editorial))
    checks.append(_guard("HF_TOKEN", False, partial(_check_gated_credentials, environment)))
    return Report(
        tuple(
            replace(
                c,
                name=_redact(c.name, environment.env),
                detail=_redact(c.detail, environment.env),
            )
            for c in checks
        )
    )


def render(report: Report) -> str:
    sections = (
        ("Required", [c for c in report.checks if c.required]),
        (
            "Optional (later phases)",
            [c for c in report.checks if not c.required and c.status is not Status.OFF],
        ),
        ("Disabled", [c for c in report.checks if c.status is Status.OFF]),
    )
    lines = ["cutc doctor: Phase 1A profile"]
    for title, checks in sections:
        if checks:
            lines += ["", title]
            lines += [f"  [{c.status}] {c.name}: {c.detail}" for c in checks]
    failures = sum(c.required and c.status is Status.FAIL for c in report.checks)
    warnings = sum(c.status is Status.WARN for c in report.checks)
    verdict = "ready" if report.ok else "not ready"
    lines += ["", f"Result: {verdict} ({failures} failure(s), {warnings} warning(s))"]
    return "\n".join(lines)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="cutc", description="Compile recordings into OpenTimelineIO cuts.", allow_abbrev=False
    )
    commands = parser.add_subparsers(dest="command", metavar="COMMAND")
    doctor = commands.add_parser(
        "doctor",
        help="check the environment without changing it",
        description="Check the Phase 1A environment. Exits nonzero if a requirement is missing.",
        epilog=f"Set {EDITORIAL_CLI_VARIABLE} to check an editorial CLI other than codex.",
        allow_abbrev=False,
    )
    doctor.add_argument(
        "--with-vision", action="store_true", help="also require Gemini vision credentials"
    )
    return parser


def main(argv: Sequence[str] | None = None, *, environment: Environment | None = None) -> int:
    parser = _parser()
    arguments = parser.parse_args(argv)
    if arguments.command is None:
        parser.print_help(sys.stderr)
        return 2
    report = run_doctor(environment or Environment.system(), with_vision=arguments.with_vision)
    print(render(report))
    return 0 if report.ok else 1
