import platform

from click.testing import CliRunner

from gha_ci_hello.cli import main


def test_says_hello_world() -> None:
    result = CliRunner().invoke(main)
    assert result.exit_code == 0
    assert result.output == "hello world\n"


def test_greets_by_name() -> None:
    result = CliRunner().invoke(main, ["--name", "octocat"])
    assert result.exit_code == 0
    assert result.output == "hello octocat\n"


def test_verbose_reports_architecture() -> None:
    result = CliRunner().invoke(main, ["--verbose"])
    assert result.exit_code == 0
    assert platform.machine() in result.output
