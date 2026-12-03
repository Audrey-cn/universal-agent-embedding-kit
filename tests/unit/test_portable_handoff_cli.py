"""The portable CLI requires explicit trust and preserves the checked request."""

import json

from click.testing import CliRunner

from src.cli import main
from tests.unit.test_portable_handoff import fixture


def test_cli_export_verify_import(tmp_path):
    args = fixture(tmp_path)
    bundle = tmp_path / "bundle.zip"
    options = ["workflow-bundle-export", "--destination", str(bundle)]
    for key, value in args.items():
        if key == "constraints":
            for constraint in value:
                options += ["--constraint", constraint]
        else:
            options += ["--" + key.replace("_", "-"), str(value)]
    runner = CliRunner()
    result = runner.invoke(main, options)
    assert result.exit_code == 0, result.output
    trusted = json.loads(result.output)["sha256"]
    result = runner.invoke(
        main, ["workflow-bundle-verify", "--bundle", str(bundle), "--trusted-sha256", trusted]
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["passed"] is True
    result = runner.invoke(
        main,
        [
            "workflow-bundle-import",
            "--bundle",
            str(bundle),
            "--trusted-sha256",
            trusted,
            "--workspace-parent",
            str(tmp_path),
        ],
    )
    assert result.exit_code == 0, result.output
    assert json.loads(result.output)["status"] == "ready_for_fresh_host"
    for command in ["workflow-bundle-verify", "workflow-bundle-import"]:
        result = runner.invoke(main, [command, "--bundle", str(bundle)])
        assert result.exit_code == 2 and "--trusted-sha256" in result.output


def test_cli_failure_is_a_click_error_without_creating_workspace(tmp_path):
    runner = CliRunner()
    bundle = tmp_path / "not-a-zip"
    bundle.write_bytes(b"bad")
    result = runner.invoke(
        main,
        [
            "workflow-bundle-import",
            "--bundle",
            str(bundle),
            "--trusted-sha256",
            "0" * 64,
            "--workspace-parent",
            str(tmp_path),
        ],
    )
    assert result.exit_code == 1
    assert "Error:" in result.output and "SHA-256" in result.output
    assert not list(tmp_path.glob("uaek-rpe-*"))
    result = runner.invoke(main, ["workflow-bundle-export"])
    assert result.exit_code == 2 and "--destination" in result.output
