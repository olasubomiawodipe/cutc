"""Deterministic preflight tests: no external ML packages, credentials or media tools needed."""

import importlib
import socket
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from cutc.cli import Check, Environment, Report, Status, run_doctor

SECRET_HF = "hf_SENTINEL_4f1c9a7e2b"
SECRET_GEMINI = "AIzaSENTINEL-8d3e6b0c5a"
REQUIREMENTS = (
    "pydantic<3,>=2.7",
    "opentimelineio<0.19,>=0.17",
    "packaging<27,>=24",
    'pytest<10,>=8; extra == "dev"',
)
VERSIONS = {"pydantic": "2.14.4", "opentimelineio": "0.18.1", "packaging": "26.4"}
MODEL_DIR = "models--pyannote--speaker-diarization-community-1"


class FakeRunner:
    def __init__(self, outputs: Mapping[str, bytes | BaseException | int] | None = None) -> None:
        self.outputs = dict(outputs or {})
        self.calls: list[tuple[list[str], dict[str, str], float]] = []

    def __call__(
        self, argv: Sequence[str], env: Mapping[str, str], timeout: float
    ) -> "subprocess.CompletedProcess[bytes]":
        self.calls.append((list(argv), dict(env), timeout))
        tool = Path(argv[0]).name
        out = self.outputs.get(tool, f"{tool} version 9.1 Copyright (c) FFmpeg\n".encode())
        if isinstance(out, BaseException):
            raise out
        if isinstance(out, int):
            return subprocess.CompletedProcess(list(argv), out, b"", SECRET_HF.encode())
        return subprocess.CompletedProcess(list(argv), 0, out, b"")


def make_env(
    tmp_path: Path,
    *,
    tools: Sequence[str] = ("ffmpeg", "ffprobe"),
    versions: Mapping[str, str] = VERSIONS,
    env: Mapping[str, str] | None = None,
    runner: FakeRunner | None = None,
) -> Environment:
    return Environment(
        python_version=(3, 12, 10),
        env=dict(env or {}),
        home=tmp_path,
        which=lambda name: f"/fake/bin/{name}" if name in tools else None,
        run=runner or FakeRunner(),
        package_version=versions.get,
        requirements=lambda: REQUIREMENTS,
        import_module=importlib.import_module,
    )


def find(report: Report, name: str) -> Check:
    matches = [c for c in report.checks if c.name == name]
    assert len(matches) == 1, f"expected one {name!r} check in {report.checks}"
    return matches[0]


def assert_required_failure(report: Report, name: str) -> Check:
    check = find(report, name)
    assert (check.status, check.required) == (Status.FAIL, True)
    assert not report.ok
    return check


def test_healthy_phase_1a_environment(tmp_path: Path) -> None:
    report = run_doctor(make_env(tmp_path))
    assert report.ok
    for name in ("Python", "pydantic", "opentimelineio", "packaging", "OTIO adapter"):
        assert find(report, name).status is Status.OK
    assert "9.1" in find(report, "ffmpeg").detail
    assert "9.1" in find(report, "ffprobe").detail
    assert "pytest" not in {c.name for c in report.checks}


@pytest.mark.parametrize("version", [(3, 11, 9), (3, 13, 0), (2, 7, 18)])
def test_unsupported_python(tmp_path: Path, version: tuple[int, int, int]) -> None:
    report = run_doctor(replace(make_env(tmp_path), python_version=version))
    assert "3.12" in assert_required_failure(report, "Python").detail


@pytest.mark.parametrize("package", ["pydantic", "opentimelineio", "packaging"])
def test_missing_required_package(tmp_path: Path, package: str) -> None:
    versions = {k: v for k, v in VERSIONS.items() if k != package}
    report = run_doctor(make_env(tmp_path, versions=versions))
    assert "not installed" in assert_required_failure(report, package).detail


@pytest.mark.parametrize("version", ["1.10.0", "3.0.0", "not-a-version"])
def test_incompatible_package_version(tmp_path: Path, version: str) -> None:
    report = run_doctor(make_env(tmp_path, versions={**VERSIONS, "pydantic": version}))
    assert_required_failure(report, "pydantic")


def test_unreadable_distribution_metadata(tmp_path: Path) -> None:
    def missing() -> Sequence[str]:
        raise importlib.metadata.PackageNotFoundError("cutc")

    report = run_doctor(replace(make_env(tmp_path), requirements=missing))
    assert_required_failure(report, "cutc metadata")


def _failing_import(broken: str, error: BaseException) -> Any:
    def import_module(name: str) -> Any:
        if name == broken:
            raise error
        return importlib.import_module(name)

    return import_module


@pytest.mark.parametrize("package", ["pydantic", "packaging"])
def test_installed_but_unimportable_package(tmp_path: Path, package: str) -> None:
    environment = replace(
        make_env(tmp_path), import_module=_failing_import(package, ImportError(SECRET_HF))
    )
    report = run_doctor(environment)
    assert_required_failure(report, package)
    assert SECRET_HF not in repr(report)


def test_otio_import_failure(tmp_path: Path) -> None:
    environment = replace(
        make_env(tmp_path, env={"HF_TOKEN": SECRET_HF}),
        import_module=_failing_import("opentimelineio", RuntimeError(f"boom {SECRET_HF}")),
    )
    report = run_doctor(environment)
    assert "RuntimeError" in assert_required_failure(report, "OTIO adapter").detail
    assert SECRET_HF not in repr(report)


class _Adapters:
    def __init__(self, names: list[str]) -> None:
        self.names = names

    def available_adapter_names(self) -> list[str]:
        return self.names

    def write_to_string(self, *args: object, **kwargs: object) -> str:
        raise ValueError(SECRET_GEMINI)


@pytest.mark.parametrize("names", [[], ["otio_json"]])
def test_otio_adapter_missing_or_broken(tmp_path: Path, names: list[str]) -> None:
    class FakeOtio:
        adapters = _Adapters(names)

        class schema:
            @staticmethod
            def Timeline(name: str) -> object:
                return object()

    def import_module(name: str) -> Any:
        return FakeOtio if name == "opentimelineio" else importlib.import_module(name)

    report = run_doctor(replace(make_env(tmp_path), import_module=import_module))
    assert_required_failure(report, "OTIO adapter")
    assert SECRET_GEMINI not in repr(report)


@pytest.mark.parametrize(("missing", "present"), [("ffmpeg", "ffprobe"), ("ffprobe", "ffmpeg")])
def test_missing_media_tool(tmp_path: Path, missing: str, present: str) -> None:
    report = run_doctor(make_env(tmp_path, tools=(present,)))
    assert "not found" in assert_required_failure(report, missing).detail
    assert find(report, present).status is Status.OK


@pytest.mark.parametrize("tool", ["ffmpeg", "ffprobe"])
@pytest.mark.parametrize(
    ("outcome", "expected"),
    [
        (subprocess.TimeoutExpired(["x"], 10, output=SECRET_HF.encode()), "timed out"),
        (PermissionError(SECRET_HF), "could not be executed"),
        (1, "exit status 1"),
        (b"", "unrecognized version output"),
        (b"\xff\xfe\x00garbage", "unrecognized version output"),
        (f"error: {SECRET_HF}\n".encode(), "unrecognized version output"),
        (b"ffmpeg version unknown\n", "unrecognized version output"),
    ],
)
def test_subprocess_problems(
    tmp_path: Path, tool: str, outcome: bytes | BaseException | int, expected: str
) -> None:
    runner = FakeRunner({tool: outcome})
    report = run_doctor(make_env(tmp_path, runner=runner, env={"HF_TOKEN": SECRET_HF}))
    assert expected in assert_required_failure(report, tool).detail
    assert SECRET_HF not in repr(report)


@pytest.mark.parametrize("version", ["6.1.1", "n7.0", "N-118432-g1a2b3c4", "7.1-static"])
def test_accepts_real_world_version_strings(tmp_path: Path, version: str) -> None:
    runner = FakeRunner({"ffmpeg": f"ffmpeg version {version} Copyright\n".encode()})
    report = run_doctor(make_env(tmp_path, runner=runner))
    assert version in find(report, "ffmpeg").detail


@given(st.binary(max_size=300))
def test_arbitrary_version_output_never_crashes(output: bytes) -> None:
    runner = FakeRunner({"ffmpeg": output})
    report = run_doctor(make_env(Path("/nonexistent"), runner=runner))
    assert find(report, "ffmpeg").status in (Status.OK, Status.FAIL)


def test_subprocesses_are_bounded_scrubbed_and_version_only(tmp_path: Path) -> None:
    runner = FakeRunner()
    env = {"HF_TOKEN": SECRET_HF, "GEMINI_API_KEY": SECRET_GEMINI, "FFREPORT": "1", "PATH": "/x"}
    run_doctor(make_env(tmp_path, runner=runner, env=env), with_vision=True)
    assert [argv for argv, _, _ in runner.calls] == [
        ["/fake/bin/ffmpeg", "-version"],
        ["/fake/bin/ffprobe", "-version"],
    ]
    for _, child_env, timeout in runner.calls:
        assert child_env == {"PATH": "/x"}
        assert 0 < timeout <= 30


def test_missing_optional_dependencies_do_not_fail(tmp_path: Path) -> None:
    report = run_doctor(make_env(tmp_path))
    for name in ("WhisperX", "pyannote.audio", "Editorial CLI (codex)"):
        check = find(report, name)
        assert (check.status, check.required) == (Status.WARN, False)
    assert report.ok


def test_present_optional_dependencies(tmp_path: Path) -> None:
    versions = {**VERSIONS, "whisperx": "3.4.2", "pyannote.audio": "4.0.1"}
    environment = make_env(tmp_path, versions=versions, tools=("ffmpeg", "ffprobe", "codex"))
    report = run_doctor(environment)
    for name in ("WhisperX", "pyannote.audio", "Editorial CLI (codex)"):
        assert find(report, name).status is Status.OK


def test_configured_editorial_cli(tmp_path: Path) -> None:
    environment = make_env(
        tmp_path, env={"CUTC_EDITORIAL_CLI": "mycli"}, tools=("ffmpeg", "ffprobe", "mycli")
    )
    assert find(run_doctor(environment), "Editorial CLI (mycli)").status is Status.OK


def test_default_profile_needs_no_credentials(tmp_path: Path) -> None:
    report = run_doctor(make_env(tmp_path))
    assert report.ok
    assert find(report, "HF_TOKEN").status is Status.OFF
    assert find(report, "Gemini vision").status is Status.OFF


class _RecordingEnv(dict[str, str]):
    def __init__(self) -> None:
        super().__init__()
        self.read: set[str] = set()

    def get(self, key: str, default: Any = None) -> Any:
        self.read.add(key)
        return super().get(key, default)

    def __getitem__(self, key: str) -> str:
        self.read.add(key)
        return super().__getitem__(key)


def test_disabled_vision_never_checks_gemini_credentials(tmp_path: Path) -> None:
    env = _RecordingEnv()
    report = run_doctor(replace(make_env(tmp_path), env=env))
    assert find(report, "Gemini vision").status is Status.OFF
    assert "GEMINI_API_KEY" not in env.read


@pytest.mark.parametrize("env", [{}, {"GEMINI_API_KEY": "   "}])
def test_explicit_vision_without_key_fails(tmp_path: Path, env: dict[str, str]) -> None:
    report = run_doctor(make_env(tmp_path, env=env), with_vision=True)
    assert "GEMINI_API_KEY" in assert_required_failure(report, "Gemini vision").detail


def test_explicit_vision_with_key_does_not_claim_authorization(tmp_path: Path) -> None:
    env = {"GEMINI_API_KEY": SECRET_GEMINI}
    report = run_doctor(make_env(tmp_path, env=env), with_vision=True)
    check = find(report, "Gemini vision")
    assert (check.status, check.required) == (Status.OK, True)
    assert "authorization not verified" in check.detail
    assert report.ok


def _with_pyannote(tmp_path: Path, env: Mapping[str, str] | None = None) -> Environment:
    return make_env(tmp_path, versions={**VERSIONS, "pyannote.audio": "4.0.1"}, env=env)


def _cache_model(hub: Path) -> None:
    snapshot = hub / MODEL_DIR / "snapshots" / "abc123"
    snapshot.mkdir(parents=True)
    (snapshot / "config.yaml").write_text("x")


@pytest.mark.parametrize(
    ("variable", "suffix"),
    [(None, ".cache/huggingface/hub"), ("HF_HOME", "hfhome/hub"), ("HF_HUB_CACHE", "hubcache")],
)
def test_cached_model_needs_no_token(tmp_path: Path, variable: str | None, suffix: str) -> None:
    _cache_model(tmp_path / suffix)
    roots = {"HF_HOME": tmp_path / "hfhome", "HF_HUB_CACHE": tmp_path / "hubcache"}
    env = {variable: str(roots[variable])} if variable else {}
    check = find(run_doctor(_with_pyannote(tmp_path, env)), "HF_TOKEN")
    assert check.status is Status.OFF
    assert "cached" in check.detail


def test_uncached_model_without_token_warns(tmp_path: Path) -> None:
    (tmp_path / ".cache/huggingface/hub" / MODEL_DIR / "snapshots").mkdir(parents=True)
    report = run_doctor(_with_pyannote(tmp_path))
    assert find(report, "HF_TOKEN").status is Status.WARN
    assert report.ok


@pytest.mark.parametrize("source", ["env", "file"])
def test_token_presence_is_not_authorization(tmp_path: Path, source: str) -> None:
    env = {"HF_TOKEN": SECRET_HF} if source == "env" else {}
    if source == "file":
        token = tmp_path / ".cache/huggingface/token"
        token.parent.mkdir(parents=True)
        token.write_text(SECRET_HF)
    report = run_doctor(_with_pyannote(tmp_path, env))
    check = find(report, "HF_TOKEN")
    assert check.status is Status.OK
    assert "authorization not verified" in check.detail
    assert SECRET_HF not in repr(report)


def test_secrets_are_redacted_even_from_version_strings(tmp_path: Path) -> None:
    runner = FakeRunner({"ffmpeg": f"ffmpeg version 1-{SECRET_HF}\n".encode()})
    environment = make_env(
        tmp_path,
        runner=runner,
        versions={**VERSIONS, "whisperx": SECRET_GEMINI},
        env={"HF_TOKEN": SECRET_HF, "GEMINI_API_KEY": SECRET_GEMINI},
    )
    report = run_doctor(environment)
    assert "[redacted]" in find(report, "ffmpeg").detail
    assert SECRET_HF not in repr(report)
    assert SECRET_GEMINI not in repr(report)
    assert SECRET_HF not in repr(environment)
    assert SECRET_GEMINI not in repr(environment)


def test_unexpected_probe_error_is_contained(tmp_path: Path) -> None:
    def which(name: str) -> str | None:
        raise RuntimeError(SECRET_HF)

    report = run_doctor(replace(make_env(tmp_path), which=which))
    assert_required_failure(report, "ffmpeg")
    assert find(report, "Editorial CLI (codex)").status is Status.WARN
    assert SECRET_HF not in repr(report)


def test_no_install_inference_or_network(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("forbidden activity")

    for target in ("socket", "create_connection", "getaddrinfo"):
        monkeypatch.setattr(socket, target, forbidden)
    for target in ("run", "Popen"):
        monkeypatch.setattr(subprocess, target, forbidden)
    imported: list[str] = []

    def import_module(name: str) -> Any:
        imported.append(name)
        return importlib.import_module(name)

    versions = {**VERSIONS, "whisperx": "3.4.2", "pyannote.audio": "4.0.1"}
    environment = replace(make_env(tmp_path, versions=versions), import_module=import_module)
    before = sorted(tmp_path.rglob("*"))
    report = run_doctor(environment, with_vision=True)
    assert find(report, "OTIO adapter").status is Status.OK
    assert set(imported) <= {"pydantic", "packaging", "packaging.requirements", "opentimelineio"}
    assert sorted(tmp_path.rglob("*")) == before


def test_system_environment_runner_is_usable() -> None:
    import sys

    environment = Environment.system()
    result = environment.run([sys.executable, "-c", "print('hi')"], {}, 30)
    assert result.returncode == 0
    assert result.stdout.strip() == b"hi"
    assert environment.package_version("cutc-definitely-absent") is None
    assert any(r.startswith("pydantic") for r in environment.requirements())


@pytest.mark.parametrize(
    ("variable", "value", "suffix"),
    [("HF_HOME", "~/hfhome", "hfhome/hub"), ("HF_HUB_CACHE", "~/hubcache", "hubcache")],
)
def test_cache_paths_expand_the_home_directory(
    tmp_path: Path, variable: str, value: str, suffix: str
) -> None:
    _cache_model(tmp_path / suffix)
    report = run_doctor(_with_pyannote(tmp_path, {variable: value}))
    assert find(report, "HF_TOKEN").status is Status.OFF
