"""CLI contract: help text, exit statuses and rendered sections."""

from dataclasses import replace
from pathlib import Path

import pytest

from cutc.cli import main
from tests.unit.test_doctor import SECRET_GEMINI, make_env


@pytest.mark.parametrize(
    ("argv", "expected"),
    [(["--help"], "doctor"), (["doctor", "--help"], "--with-vision")],
)
def test_help(argv: list[str], expected: str, capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_info:
        main(argv)
    assert exit_info.value.code == 0
    assert expected in capsys.readouterr().out


@pytest.mark.parametrize("argv", [[], ["ingest"], ["doctor", "--with"]])
def test_usage_errors(argv: list[str], tmp_path: Path) -> None:
    try:
        code: object = main(argv, environment=make_env(tmp_path))
    except SystemExit as exc:
        code = exc.code
    assert code == 2


def test_healthy_doctor_exits_zero(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["doctor"], environment=make_env(tmp_path)) == 0
    out = capsys.readouterr().out
    for text in ("Required", "Optional", "Disabled", "warning", "environment check"):
        assert text in out


def test_failed_doctor_exits_one(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    environment = replace(make_env(tmp_path), which=lambda name: None)
    assert main(["doctor"], environment=environment) == 1
    assert "FAIL" in capsys.readouterr().out


def test_with_vision_flag(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["doctor", "--with-vision"], environment=make_env(tmp_path)) == 1
    env = {"GEMINI_API_KEY": SECRET_GEMINI}
    assert main(["doctor", "--with-vision"], environment=make_env(tmp_path, env=env)) == 0
    captured = capsys.readouterr()
    assert SECRET_GEMINI not in captured.out + captured.err
