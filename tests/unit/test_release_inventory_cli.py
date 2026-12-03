"""Public inventory CLI prepares plans without starting or approving a Host."""

import hashlib
import json
from pathlib import Path
from zipfile import ZipFile

from click.testing import CliRunner

from src.cli import main


def config_fixture(root):
    root = Path(root).resolve()
    (root / "pyproject.toml").write_text(
        '[project]\nname="demo"\nversion="1.0"\ndependencies=["Zeta_pkg>=1"]\n'
    )
    with ZipFile(root / "demo.whl", "w") as wheel:
        wheel.writestr(
            "demo-1.0.dist-info/METADATA",
            "Metadata-Version: 2.1\nName: demo\nVersion: 1.0\nRequires-Dist: Zeta-pkg>=1\n\n",
        )
    (root / "tests").mkdir()
    (root / "tests/test_current.py").write_text("def test_smoke():\n    assert True\n")
    (root / "ci.yml").write_text(
        "jobs:\n  check:\n    runs-on: windows-latest\n    steps:\n"
        '      - run: python -m pytest tests/test_current.py -k "ok or smoke"\n'
    )
    (root / "review.json").write_text(
        json.dumps({"results": [{"name": "binding", "passed": False, "seconds": 0.1}]})
    )
    config = root / "config.json"
    config.write_text(
        json.dumps(
            {
                "schema": "uaek.release-inventory-config/v1",
                "projects": [{"id": "tool", "pyproject": "pyproject.toml", "wheel": "demo.whl"}],
                "workflows": [{"project": "tool", "path": "ci.yml"}],
                "reviews": [{"project": "tool", "path": "review.json"}],
                "runner": "windows-latest",
            }
        )
    )
    return config


def files(root):
    return {
        str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in root.rglob("*")
        if p.is_file()
    }


def test_cli_prepare_is_unapproved_repeatable_and_existing_destination_is_preserved(tmp_path):
    config = config_fixture(tmp_path)
    runner = CliRunner()
    results = []
    for name in ["first", "second"]:
        result = runner.invoke(
            main,
            [
                "release-inventory",
                "prepare",
                "--config",
                str(config),
                "--destination",
                str(tmp_path / name),
            ],
        )
        assert result.exit_code == 0, result.output
        value = json.loads(result.output)
        assert value["status"] == "prepared_unapproved"
        assert value["confirmation_required"] is True and value["approval_inherited"] is False
        assert len(value["items"]) == 3 and not list((tmp_path / name).rglob("*.sqlite"))
        results.append(value)
    assert results[0]["prepared"] != results[1]["prepared"]
    old = files(tmp_path / "first")
    result = runner.invoke(
        main,
        [
            "release-inventory",
            "prepare",
            "--config",
            str(config),
            "--destination",
            str(tmp_path / "first"),
        ],
    )
    assert result.exit_code == 1 and "Error:" in result.output
    assert files(tmp_path / "first") == old


def test_cli_verify_requires_pinned_manifest_and_refuses_missing_batch(tmp_path):
    runner = CliRunner()
    result = runner.invoke(
        main,
        [
            "release-inventory",
            "verify",
            "--prepared",
            str(tmp_path),
            "--batch",
            str(tmp_path / "batch"),
            "--destination",
            str(tmp_path / "out"),
        ],
    )
    assert result.exit_code == 2 and "--trusted-manifest-sha256" in result.output
    config = config_fixture(tmp_path)
    result = runner.invoke(
        main,
        [
            "release-inventory",
            "prepare",
            "--config",
            str(config),
            "--destination",
            str(tmp_path / "prepared"),
        ],
    )
    assert result.exit_code == 0, result.output
    value = json.loads(result.output)
    result = runner.invoke(
        main,
        [
            "release-inventory",
            "verify",
            "--prepared",
            value["prepared"],
            "--trusted-manifest-sha256",
            value["manifest_sha256"],
            "--batch",
            str(tmp_path / "missing-batch"),
            "--destination",
            str(tmp_path / "out"),
        ],
    )
    assert result.exit_code == 1 and "Error:" in result.output
    assert not (tmp_path / "out").exists()


def test_cli_invalid_config_returns_click_error_without_destination(tmp_path):
    config = tmp_path / "invalid.json"
    config.write_text("{}")
    result = CliRunner().invoke(
        main,
        [
            "release-inventory",
            "prepare",
            "--config",
            str(config),
            "--destination",
            str(tmp_path / "out"),
        ],
    )
    assert result.exit_code == 1 and "Error:" in result.output
    assert not (tmp_path / "out").exists()
