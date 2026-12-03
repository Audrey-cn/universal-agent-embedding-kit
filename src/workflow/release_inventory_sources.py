"""Collect bounded release evidence without executing commands or granting approval."""

from __future__ import annotations

import hashlib
import io
import json
import re
import shlex
import tomllib
import zipfile
from decimal import Decimal
from email.parser import BytesParser
from email.policy import compat32
from pathlib import Path

import yaml

from src.workflow.portable_handoff import _plain_path, _read

_MIB = 1024 * 1024
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,63}")
_TEST = re.compile(r"tests/(?:[A-Za-z0-9_.-]+/)*test_[A-Za-z0-9_.-]+\.py")
_PYTEST = re.compile(r"^(?:pytest|python3?\s+-m\s+pytest)(?:\s|$)")


class _Number(str):
    """Keep the JSON number spelling distinct from JSON strings."""


class _YamlString(str):
    line: int
    end_line: int


class _LiteralLoader(yaml.SafeLoader):
    def __init__(self, stream):
        super().__init__(stream)
        self.depth = self.nodes_seen = 0

    def compose_node(self, parent, index):
        event = self.peek_event()
        if isinstance(event, yaml.AliasEvent) or getattr(event, "anchor", None) is not None:
            raise ValueError("YAML anchors and aliases are unsupported")
        self.depth += 1
        self.nodes_seen += 1
        if self.depth > 32 or self.nodes_seen > 20_000:
            raise ValueError("YAML nesting or node limit exceeded")
        try:
            return super().compose_node(parent, index)
        finally:
            self.depth -= 1

    def construct_mapping(self, node, deep=False):
        result = {}
        for key_node, value_node in node.value:
            if key_node.tag == "tag:yaml.org,2002:merge":
                raise ValueError("YAML merge keys are unsupported")
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, (str, int, float, bool, type(None))):
                raise ValueError("unsupported YAML mapping key")
            if key in result:
                raise ValueError("duplicate YAML mapping key")
            result[key] = self.construct_object(value_node, deep=deep)
        return result


def _yaml_string(loader, node):
    value = _YamlString(loader.construct_scalar(node))
    value.line = node.start_mark.line + 1
    value.end_line = node.end_mark.line + 1
    return value


_LiteralLoader.add_constructor("tag:yaml.org,2002:str", _yaml_string)


def _json(raw: bytes, *, numbers=False) -> dict:
    def unique(pairs):
        value = dict(pairs)
        if len(value) != len(pairs):
            raise ValueError("duplicate JSON field")
        return value

    def invalid(value):
        raise ValueError(f"invalid JSON constant: {value}")

    try:
        value = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=unique,
            parse_constant=invalid,
            parse_int=_Number if numbers else int,
            parse_float=_Number if numbers else float,
        )
        pending = [(value, 0)]
        count = 0
        while pending:
            current, depth = pending.pop()
            count += 1
            if depth > 32 or count > 100_000:
                raise ValueError("JSON nesting or node limit exceeded")
            children = current.values() if isinstance(current, dict) else current
            if isinstance(current, (dict, list)):
                pending.extend((child, depth + 1) for child in children)
    except (UnicodeError, RecursionError) as exc:
        raise ValueError("invalid JSON source") from exc
    if type(value) is not dict:
        raise ValueError("JSON source must be an object")
    return value


def _fields(value, keys: set[str], label: str):
    if type(value) is not dict or set(value) != keys:
        raise ValueError(f"{label} must contain exactly {sorted(keys)}")


def _text(value, label: str) -> str:
    if type(value) is not str or not value.strip() or "\x00" in value:
        raise ValueError(f"{label} must be a nonblank string")
    return value


def _path(base: Path, value: str) -> Path:
    value = _text(value, "source path")
    return _plain_path(base / value)


class _Sources:
    def __init__(self):
        self.sources = []
        self.raw_by_path: dict[str, bytes] = {}
        self.limits = {}
        self.size = 0

    def capture(self, path: Path, role: str, limit: int) -> bytes:
        path = _plain_path(path)
        key = str(path)
        if key in self.raw_by_path:
            raw = self.raw_by_path[key]
            if len(raw) > limit:
                raise ValueError("source exceeds its role size limit")
            return raw
        raw = _read(path, limit)
        self.size += len(raw)
        if self.size > 128 * _MIB:
            raise ValueError("release inventory sources exceed total size limit")
        self.raw_by_path[key] = raw
        self.limits[key] = limit
        self.sources.append(
            {
                "original_path": key,
                "sha256": hashlib.sha256(raw).hexdigest(),
                "raw": raw,
                "role": role,
            }
        )
        return raw

    def unchanged(self):
        for source in self.sources:
            path = source["original_path"]
            if _read(Path(path), self.limits[path]) != source["raw"]:
                raise ValueError(f"original source changed during collection: {path}")


def _config(document: dict, base: Path) -> tuple[dict, list, list, list]:
    _fields(document, {"schema", "projects", "workflows", "reviews", "runner"}, "config")
    if document["schema"] != "uaek.release-inventory-config/v1":
        raise ValueError("unsupported release inventory config schema")
    runner = _text(document["runner"], "runner")
    if any(char in runner for char in "${}\n\r"):
        raise ValueError("runner must be literal")
    for key in ("projects", "workflows", "reviews"):
        if type(document[key]) is not list or not 1 <= len(document[key]) <= 10:
            raise ValueError(f"{key} must contain 1..10 entries")
    projects, known = [], set()
    for entry in document["projects"]:
        _fields(entry, {"id", "pyproject", "wheel"}, "project")
        identifier = _text(entry["id"], "project id")
        if not _ID.fullmatch(identifier) or identifier.casefold() in known:
            raise ValueError("project IDs must be safe and unique case-insensitively")
        known.add(identifier.casefold())
        projects.append(
            {
                **entry,
                "pyproject": _path(base, entry["pyproject"]),
                "wheel": _path(base, entry["wheel"]),
            }
        )
    identifiers = {entry["id"] for entry in projects}
    groups = []
    for kind in ("workflows", "reviews"):
        result, seen = [], set()
        for entry in document[kind]:
            _fields(entry, {"project", "path"}, kind)
            if type(entry["project"]) is not str or entry["project"] not in identifiers:
                raise ValueError(f"{kind} references an unknown project")
            path = _path(base, entry["path"])
            source_key = entry["project"], str(path)
            if source_key in seen:
                raise ValueError(f"duplicate {kind} source")
            seen.add(source_key)
            result.append({**entry, "absolute": path})
        groups.append(result)
    return document, projects, groups[0], groups[1]


def _package(requirement: str) -> str:
    _text(requirement, "requirement")
    match = re.match(r"^([A-Za-z0-9][A-Za-z0-9._-]*)(?=\s|\[|[<>=!~;@]|$)", requirement)
    if match is None:
        raise ValueError(f"unsupported dependency requirement: {requirement!r}")
    return re.sub(r"[-_.]+", "-", match.group(1)).lower()


def _dependencies(projects: list, sources: _Sources) -> list:
    rows, declarations = [], {}
    for project in projects:
        path = project["pyproject"]
        try:
            document = tomllib.loads(sources.capture(path, "pyproject", _MIB).decode("utf-8"))
        except (UnicodeError, tomllib.TOMLDecodeError) as exc:
            raise ValueError("invalid pyproject TOML") from exc
        metadata = document.get("project")
        if type(metadata) is not dict:
            raise ValueError("pyproject must declare project metadata")
        name, version = (
            _text(metadata.get(field), f"project {field}") for field in ("name", "version")
        )
        dynamic = metadata.get("dynamic", [])
        if type(dynamic) is not list or any(
            field in dynamic
            for field in ("name", "version", "dependencies", "optional-dependencies")
        ):
            raise ValueError("dynamic project release metadata is unsupported")
        declarations[project["id"]] = name, version
        groups = metadata.get("optional-dependencies", {})
        if type(groups) is not dict or any(type(key) is not str for key in groups):
            raise ValueError("optional dependencies must be a mapping of groups")
        for group, requirements in [("runtime", metadata.get("dependencies", [])), *groups.items()]:
            if type(requirements) is not list:
                raise ValueError("dependency groups must be arrays")
            for index, requirement in enumerate(requirements):
                location = (
                    f"project.dependencies[{index}]"
                    if group == "runtime"
                    else f"project.optional-dependencies.{group}[{index}]"
                )
                rows.append(
                    [
                        project["id"],
                        _package(requirement),
                        group,
                        requirement,
                        "pyproject",
                        str(path),
                        location,
                    ]
                )
    for project in projects:
        wheel = project["wheel"]
        raw = sources.capture(wheel, "release_wheel", 32 * _MIB)
        try:
            with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                members = archive.infolist()
                if len(members) > 4096 or len({info.filename for info in members}) != len(members):
                    raise ValueError("wheel has excessive or duplicate members")
                metadata = [
                    info for info in members if info.filename.endswith(".dist-info/METADATA")
                ]
                if len(metadata) != 1 or metadata[0].file_size > _MIB:
                    raise ValueError("wheel must have one bounded METADATA member")
                member = metadata[0].filename
                with archive.open(metadata[0]) as stream:
                    data = stream.read(_MIB + 1)
                if len(data) > _MIB:
                    raise ValueError("wheel METADATA exceeds size limit")
        except (zipfile.BadZipFile, RuntimeError, NotImplementedError) as exc:
            raise ValueError("invalid wheel archive") from exc
        metadata = BytesParser(policy=compat32).parsebytes(data)
        name, version = declarations[project["id"]]
        if (
            len(metadata.get_all("Name", [])) != 1
            or len(metadata.get_all("Version", [])) != 1
            or re.sub(r"[-_.]+", "-", metadata["Name"]).lower()
            != re.sub(r"[-_.]+", "-", name).lower()
            or metadata["Version"] != version
        ):
            raise ValueError("wheel name/version differs from pyproject declaration")
        for index, requirement in enumerate(metadata.get_all("Requires-Dist", [])):
            marker = requirement.partition(";")[2].strip()
            extra = re.fullmatch(r'extra\s*==\s*[\'"]([^\'"]+)[\'"]', marker)
            if marker and extra is None:
                raise ValueError(f"unsupported wheel dependency marker: {marker}")
            rows.append(
                [
                    project["id"],
                    _package(requirement),
                    extra.group(1) if extra else "runtime",
                    requirement,
                    "wheel_metadata",
                    str(wheel),
                    f"{member}#Requires-Dist[{index}]",
                ]
            )
    return rows


def _shell_pytest(command: str) -> bool:
    # Keep quotes here so punctuation inside an echo argument cannot become a
    # command separator. Unquote only the words following a real separator.
    lexer = shlex.shlex(command, posix=False, punctuation_chars=";&|\n")
    lexer.whitespace = " \t\r"
    lexer.whitespace_split = True
    try:
        tokens = list(lexer)
    except ValueError as exc:
        if "pytest" in command:
            raise ValueError("invalid wrapped pytest quoting") from exc
        return False
    for index, token in enumerate(tokens):
        if token and set(token) <= set(";&|\n"):
            words = [word.strip("'\"") for word in tokens[index + 1 : index + 4]]
            if _PYTEST.match(" ".join(words)):
                return True
    return False


def _command(command: str) -> tuple[list[str], str] | None:
    original = str(command)
    command = re.sub(r"\\\r?\n[ \t]*", " ", original).strip()
    if not _PYTEST.match(command):
        if _shell_pytest(command) or command.startswith("${{"):
            raise ValueError("unsupported dynamic or wrapped pytest command")
        return None
    if "\n" in command or "\r" in command or any(char in command for char in "$`"):
        raise ValueError("pytest command must be a single literal command")
    try:
        lexer = shlex.shlex(command, posix=True, punctuation_chars=";&|<>")
        lexer.whitespace_split = True
        tokens = list(lexer)
    except ValueError as exc:
        raise ValueError("invalid literal pytest quoting") from exc
    tokens = tokens[1:] if tokens[0] == "pytest" else tokens[3:]
    paths, selection, selected = [], "", False
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if token == "-k":
            if selected or index + 1 >= len(tokens) or not tokens[index + 1].strip():
                raise ValueError("pytest requires at most one nonempty -k expression")
            selection, selected = tokens[index + 1], True
            index += 2
            continue
        if token == "-p":
            if index + 1 >= len(tokens) or not re.fullmatch(r"[A-Za-z0-9_:.-]+", tokens[index + 1]):
                raise ValueError("unsupported pytest plugin option")
            index += 2
            continue
        if token in (
            "-q",
            "-v",
            "-vv",
            "-vvv",
            "-s",
            "-x",
            "--disable-warnings",
            "--strict-markers",
            "--",
        ):
            index += 1
            continue
        if not _TEST.fullmatch(token) or any(part in (".", "..") for part in Path(token).parts):
            raise ValueError(f"unsupported literal pytest argument: {token}")
        paths.append(token)
        index += 1
    if not paths:
        raise ValueError("pytest inventory requires explicit literal test files")
    return paths, selection


def _workflows(entries: list, projects: list, sources: _Sources) -> list:
    roots = {project["id"]: project["pyproject"].parent for project in projects}
    rows = []
    for entry in entries:
        raw = sources.capture(entry["absolute"], "workflow", _MIB)
        try:
            text = raw.decode("utf-8")
            document = yaml.load(text, Loader=_LiteralLoader)
        except (UnicodeError, yaml.YAMLError, RecursionError) as exc:
            raise ValueError("invalid or unsupported workflow YAML") from exc
        if type(document) is not dict or type(document.get("jobs")) is not dict:
            raise ValueError("workflow must contain a jobs mapping")
        for identifier, job in document["jobs"].items():
            if not isinstance(identifier, str) or type(job) is not dict:
                raise ValueError("workflow jobs must be named mappings")
            runner = job.get("runs-on")
            if (
                not isinstance(runner, str)
                or not runner.strip()
                or any(char in runner for char in "${}\n\r")
            ):
                raise ValueError("workflow runs-on must be a literal string")
            steps = job.get("steps", [])
            if type(steps) is not list:
                raise ValueError("workflow steps must be an array")
            for step in steps:
                if type(step) is not dict:
                    raise ValueError("workflow steps must be mappings")
                if "run" not in step:
                    continue
                command = step["run"]
                if not isinstance(command, _YamlString):
                    raise ValueError("workflow run must be a literal string")
                parsed = _command(command)
                if parsed is None:
                    continue
                paths, selection = parsed
                occurrences: dict[str, int] = {}
                for test in paths:
                    path = _plain_path(roots[entry["project"]] / test)
                    sources.capture(path, "referenced_test", _MIB)
                    matches = [
                        number
                        for number, line in enumerate(text.splitlines(), 1)
                        if command.line <= number <= command.end_line
                        for _ in re.finditer(re.escape(test), line)
                    ]
                    occurrence = occurrences.get(test, 0)
                    if occurrence >= len(matches):
                        raise ValueError("pytest path must appear literally in workflow source")
                    occurrences[test] = occurrence + 1
                    rows.append(
                        [
                            entry["project"],
                            test,
                            entry["path"],
                            str(identifier),
                            str(runner),
                            selection,
                            str(entry["absolute"]),
                            str(matches[occurrence]),
                            str(command),
                        ]
                    )
    return rows


def _reviews(entries: list, sources: _Sources) -> tuple[list, dict]:
    rows = []
    latest: dict[tuple[str, str], bool] = {}
    for phase, entry in enumerate(entries):
        raw = sources.capture(entry["absolute"], "review", _MIB)
        document = _json(raw, numbers=True)
        if type(document.get("results")) is not list:
            raise ValueError("review must contain a results array")
        seen = set()
        for index, record in enumerate(document["results"]):
            if type(record) is not dict or not {"name", "passed", "seconds"} <= set(record):
                raise ValueError("review records require name/passed/seconds")
            case = _text(record["name"], "review case name")
            seconds = record["seconds"]
            if type(record["passed"]) is not bool or type(seconds) is not _Number:
                raise ValueError("review passed/seconds must be boolean/number")
            if not Decimal(seconds).is_finite() or Decimal(seconds) < 0:
                raise ValueError("review seconds must be finite and nonnegative")
            if case in seen:
                raise ValueError("duplicate review case within one source")
            seen.add(case)
            for field in ("type", "error"):
                if type(record.get(field, "")) is not str:
                    raise ValueError("review type/error must be strings")
            passed = record["passed"]
            latest.setdefault((entry["project"], case), passed)
            rows.append(
                [
                    entry["project"],
                    case,
                    "true" if passed else "false",
                    str(phase),
                    str(seconds),
                    record.get("type", ""),
                    record.get("error", ""),
                    str(entry["absolute"]),
                    f"/results/{index}",
                ]
            )
    passed_count = sum(latest.values())
    return rows, {
        "latest_review_total": len(latest),
        "latest_review_passed": passed_count,
        "latest_review_unresolved": len(latest) - passed_count,
    }


def collect_release_inventory(config: Path) -> dict:
    """Read immutable snapshots and literal plans; write and execute nothing."""
    config = _plain_path(config)
    sources = _Sources()
    document = _json(sources.capture(config, "config", 64 * 1024))
    document, projects, workflows, reviews = _config(document, config.parent)
    dependencies = _dependencies(projects, sources)
    regressions = _workflows(workflows, projects, sources)
    controls, observations = _reviews(reviews, sources)
    selected = [row for row in regressions if row[4] == document["runner"]]
    observations.update(
        unique_test_files=len({(row[0], row[1]) for row in selected}),
        selection_records=len({(row[0], row[1], row[5]) for row in selected}),
    )
    definitions: list[
        tuple[str, str, str, list[str], list, list[tuple[str, dict[str, str | list[str]]]]]
    ] = [
        (
            "runtime-dependencies",
            "Release runtime dependency inventory",
            "Retain complete rows whose scope is exactly runtime, preserving order and values.",
            [
                "project",
                "package",
                "scope",
                "requirement",
                "source_kind",
                "source_file",
                "source_location",
            ],
            dependencies,
            [
                ("tabular.deduplicate", {"key_columns": ["project", "package"], "keep": "first"}),
                ("tabular.filter", {"column": "scope", "operator": "equals", "value": "runtime"}),
            ],
        ),
        (
            "windows-regression-list",
            "Windows regression file and selection inventory",
            "Keep the first complete row for each project, test_path and selection_expression.",
            [
                "project",
                "test_path",
                "workflow",
                "job",
                "runner",
                "selection_expression",
                "source_file",
                "source_line",
                "command",
            ],
            regressions,
            [
                (
                    "tabular.filter",
                    {"column": "runner", "operator": "equals", "value": document["runner"]},
                ),
                (
                    "tabular.deduplicate",
                    {
                        "key_columns": ["project", "test_path", "selection_expression"],
                        "keep": "first",
                    },
                ),
            ],
        ),
        (
            "review-closure",
            "Latest passed review control inventory",
            "Retain complete rows whose passed value is exactly true, preserving order and values.",
            [
                "project",
                "case_id",
                "passed",
                "review_phase",
                "seconds",
                "error_type",
                "error",
                "source_file",
                "source_location",
            ],
            controls,
            [
                ("tabular.deduplicate", {"key_columns": ["project", "case_id"], "keep": "first"}),
                ("tabular.filter", {"column": "passed", "operator": "equals", "value": "true"}),
            ],
        ),
    ]
    items = [
        {
            "item_id": name,
            "title": title,
            "remaining": remaining,
            "header": header,
            "rows": rows,
            "steps": [
                {"capability": capability, "options": options} for capability, options in steps
            ],
        }
        for name, title, remaining, header, rows, steps in definitions
    ]
    sources.unchanged()
    return {
        "schema": "uaek.release-inventory-data/v1",
        "sources": sources.sources,
        "items": items,
        "observations": observations,
    }
