from typer.testing import CliRunner

from relay.cli.main import app


runner = CliRunner()


def test_hello_command():
    result = runner.invoke(app, ["hello"])

    assert result.exit_code == 0
    assert "Relay is alive." in result.stdout


def test_version_command():
    result = runner.invoke(app, ["version"])

    assert result.exit_code == 0
    assert "Relay v0.1.0" in result.stdout
