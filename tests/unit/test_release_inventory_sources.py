"""Source inventories are literal, bounded evidence without executing their contents."""

import hashlib
import json
import zipfile
from pathlib import Path

import pytest


def fixture(tmp_path):
    """One aliased package, two selections, and a latest unresolved review control."""
    project = tmp_path / "checkout"
    (project / "tests").mkdir(parents=True)
    (project / "tests/test_orbit.py").write_text("def test_orbit(): pass\n")
    (project / "pyproject.toml").write_text(
        '[project]\nname="stellar-kit"\nversion="1.2.3"\n'
        'dependencies=["Orbit_Core>=2,<3"]\n'
        '[project.optional-dependencies]\ndev=["pytest>=7"]\n'
    )
    wheel = tmp_path / "stellar_kit-1.2.3-py3-none-any.whl"
    write_wheel(wheel)
    workflow = project / "ci.yml"
    workflow.write_text(
        "name: fixture\njobs:\n  windows:\n    runs-on: windows-latest\n    steps:\n"
        '      - name: "mention tests/test_missing.py without executing it"\n'
        "        run: echo tests/test_missing.py\n"
        "      - run: >-\n"
        '          python3 -m pytest tests/test_orbit.py -k "slow and not cancelled"\n'
        '      - run: pytest -q -k "not slow" tests/test_orbit.py\n'
    )
    latest, earlier = tmp_path / "latest.json", tmp_path / "earlier.json"
    latest.write_text(
        '{"results":[{"name":"pending","passed":false,"seconds":1.2300},'
        '{"name":"closed","passed":true,"seconds":2e-3}]}'
    )
    earlier.write_text('{"results":[{"name":"pending","passed":true,"seconds":2}]}')
    config = tmp_path / "config.json"
    document = {
        "schema": "uaek.release-inventory-config/v1",
        "projects": [{"id": "alias", "pyproject": "checkout/pyproject.toml", "wheel": wheel.name}],
        "workflows": [{"project": "alias", "path": "checkout/ci.yml"}],
        "reviews": [
            {"project": "alias", "path": latest.name},
            {"project": "alias", "path": earlier.name},
        ],
        "runner": "windows-latest",
    }
    config.write_text(json.dumps(document))
    return config, document


def write_wheel(path, *, name="stellar_kit", version="1.2.3", requirement="Orbit_Core<3,>=2"):
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(
            "stellar_kit-1.2.3.dist-info/METADATA",
            f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n"
            f"Requires-Dist: {requirement}\n"
            'Requires-Dist: pytest>=7; extra == "dev"\n\n',
        )


def collect(path):
    from src.workflow.release_inventory_sources import collect_release_inventory

    return collect_release_inventory(path)


def item(data, item_id):
    return next(value for value in data["items"] if value["item_id"] == item_id)


def test_collect_freezes_unique_original_bytes_and_accepts_package_alias(tmp_path):
    config, _ = fixture(tmp_path)
    before = {str(path): path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()}
    data = collect(config)
    assert data["schema"] == "uaek.release-inventory-data/v1"
    assert len(data["items"]) == 3
    paths = [source["original_path"] for source in data["sources"]]
    assert paths[0] == str(config)
    assert len(paths) == len(set(paths))
    assert all(Path(path).is_absolute() for path in paths)
    for source in data["sources"]:
        assert source["raw"] == before[source["original_path"]]
        assert source["sha256"] == hashlib.sha256(source["raw"]).hexdigest()
    assert before == {
        str(path): path.read_bytes() for path in tmp_path.rglob("*") if path.is_file()
    }


def test_requirements_retain_both_source_values_and_declared_order(tmp_path):
    config, _ = fixture(tmp_path)
    result = item(collect(config), "runtime-dependencies")
    assert [row[:5] for row in result["rows"]] == [
        ["alias", "orbit-core", "runtime", "Orbit_Core>=2,<3", "pyproject"],
        ["alias", "pytest", "dev", "pytest>=7", "pyproject"],
        ["alias", "orbit-core", "runtime", "Orbit_Core<3,>=2", "wheel_metadata"],
        ["alias", "pytest", "dev", 'pytest>=7; extra == "dev"', "wheel_metadata"],
    ]
    assert result["steps"] == [
        {
            "capability": "tabular.deduplicate",
            "options": {"key_columns": ["project", "package"], "keep": "first"},
        },
        {
            "capability": "tabular.filter",
            "options": {"column": "scope", "operator": "equals", "value": "runtime"},
        },
    ]


def test_pytest_steps_preserve_selection_after_paths_and_distinct_selections(tmp_path):
    config, _ = fixture(tmp_path)
    result = item(collect(config), "windows-regression-list")
    assert [row[:6] for row in result["rows"]] == [
        [
            "alias",
            "tests/test_orbit.py",
            "checkout/ci.yml",
            "windows",
            "windows-latest",
            "slow and not cancelled",
        ],
        [
            "alias",
            "tests/test_orbit.py",
            "checkout/ci.yml",
            "windows",
            "windows-latest",
            "not slow",
        ],
    ]
    assert [row[7] for row in result["rows"]] == ["9", "10"]
    assert all("pytest" in row[8] for row in result["rows"])
    assert result["steps"][1]["options"]["key_columns"] == [
        "project",
        "test_path",
        "selection_expression",
    ]


def test_review_false_is_valid_and_latest_observations_keep_numeric_lexemes(tmp_path):
    config, _ = fixture(tmp_path)
    data = collect(config)
    rows = item(data, "review-closure")["rows"]
    assert [row[:5] for row in rows] == [
        ["alias", "pending", "false", "0", "1.2300"],
        ["alias", "closed", "true", "0", "2e-3"],
        ["alias", "pending", "true", "1", "2"],
    ]
    assert data["observations"]["latest_review_total"] == 2
    assert data["observations"]["latest_review_passed"] == 1
    assert data["observations"]["latest_review_unresolved"] == 1
    assert data["observations"]["unique_test_files"] == 1
    assert data["observations"]["selection_records"] == 2


@pytest.mark.parametrize("change", ["name", "version"])
def test_wheel_identity_mismatch_is_not_hidden_by_first_declared_requirement(tmp_path, change):
    config, document = fixture(tmp_path)
    options = {change: "wrong-package" if change == "name" else "0.0.1"}
    write_wheel(tmp_path / document["projects"][0]["wheel"], **options)
    with pytest.raises(ValueError, match="wheel.*(name|version)|Name|Version"):
        collect(config)


@pytest.mark.parametrize(
    "run",
    [
        "pytest tests/test_orbit.py && echo done",
        "pytest tests/${{ matrix.test }}.py",
        "pytest tests/*.py",
        'pytest tests/test_orbit.py -k "$SELECTION"',
        'pytest tests/test_orbit.py -k "one" -k "two"',
    ],
)
def test_dynamic_or_ambiguous_pytest_commands_fail_closed(tmp_path, run):
    config, _ = fixture(tmp_path)
    (tmp_path / "checkout/ci.yml").write_text(
        f"jobs:\n  test:\n    runs-on: windows-latest\n    steps:\n      - run: {json.dumps(run)}\n"
    )
    with pytest.raises(ValueError):
        collect(config)


@pytest.mark.parametrize(
    "text",
    [
        "jobs:\n  x:\n    runs-on: ${{ matrix.os }}\n    steps: []\n",
        "jobs:\n  x:\n    runs-on: [self-hosted, windows]\n    steps: []\n",
        "jobs:\n  x:\n    runs-on: windows-latest\n    runs-on: ubuntu-latest\n",
        "jobs: &jobs {x: {runs-on: windows-latest}}\ncopy: *jobs\n",
    ],
)
def test_unsupported_yaml_is_an_explicit_error(tmp_path, text):
    config, _ = fixture(tmp_path)
    (tmp_path / "checkout/ci.yml").write_text(text)
    with pytest.raises(ValueError):
        collect(config)


@pytest.mark.parametrize("field", ["projects", "workflows", "reviews"])
def test_unknown_config_fields_and_project_references_are_rejected(tmp_path, field):
    config, document = fixture(tmp_path)
    if field == "projects":
        document[field][0]["unknown"] = True
    else:
        document[field][0]["project"] = "unknown"
    config.write_text(json.dumps(document))
    with pytest.raises(ValueError):
        collect(config)


def test_duplicate_json_and_symlink_sources_are_rejected(tmp_path):
    config, _ = fixture(tmp_path)
    original = config.read_bytes()
    config.write_bytes(b'{"runner":"first",' + original[1:])
    with pytest.raises(ValueError, match="duplicate"):
        collect(config)
    config.write_bytes(original)
    path = tmp_path / "checkout/pyproject.toml"
    destination = tmp_path / "real.toml"
    path.rename(destination)
    path.symlink_to(destination)
    with pytest.raises(ValueError, match="symlink"):
        collect(config)


@pytest.mark.parametrize(
    "passed,seconds", [('"false"', "1"), ("true", '"1"'), ("true", "NaN"), ("true", "-1")]
)
def test_review_fields_are_typed_finite_observations(tmp_path, passed, seconds):
    config, _ = fixture(tmp_path)
    (tmp_path / "latest.json").write_text(
        '{"results":[{"name":"x","passed":' + passed + ',"seconds":' + seconds + "}]}"
    )
    with pytest.raises(ValueError):
        collect(config)


def test_test_path_must_be_regular_existing_and_beneath_project(tmp_path):
    config, _ = fixture(tmp_path)
    (tmp_path / "checkout/tests/test_orbit.py").unlink()
    with pytest.raises((ValueError, OSError)):
        collect(config)


def test_echo_quoted_pytest_mention_is_not_an_executable_test_step(tmp_path):
    config, _ = fixture(tmp_path)
    path = tmp_path / "checkout/ci.yml"
    path.write_text(
        path.read_text().replace(
            "echo tests/test_missing.py", 'echo "mention; pytest tests/test_missing.py"'
        )
    )
    rows = item(collect(config), "windows-regression-list")["rows"]
    assert len(rows) == 2
    assert {row[1] for row in rows} == {"tests/test_orbit.py"}


@pytest.mark.parametrize(
    "run",
    [
        "echo done; pytest tests/test_orbit.py",
        "echo done && pytest tests/test_orbit.py",
        'echo done; "pytest" tests/test_orbit.py',
    ],
)
def test_actual_shell_pytest_after_echo_is_still_rejected(tmp_path, run):
    config, _ = fixture(tmp_path)
    (tmp_path / "checkout/ci.yml").write_text(
        "jobs:\n  windows:\n    runs-on: windows-latest\n    steps:\n"
        f"      - run: {json.dumps(run)}\n"
    )
    with pytest.raises(ValueError):
        collect(config)
