"""Portable CSV evidence preserves bytes and derives only a fresh checked draft."""

import hashlib
import io
import json
import os
import sqlite3
import stat
import zipfile
from pathlib import Path

import pytest

from tests.test_rpe_csv_evidence import DEDUPED, RAW, _receipt


def sha(data):
    return hashlib.sha256(data).hexdigest()


def fixture(tmp_path, *, bom=False, database=False):
    source, artifact = tmp_path / "original.csv", tmp_path / "published.csv"
    source.write_bytes(RAW.encode())
    artifact.write_bytes((b"\xef\xbb\xbf" if bom else b"") + DEDUPED.encode())
    receipt = tmp_path / "original-receipt.json"
    receipt.write_text(json.dumps(_receipt("tabular.deduplicate", source, artifact), indent=2))
    expected = {
        "capability": "tabular.filter",
        "options": {"column": "region", "operator": "equals", "value": "APAC"},
    }
    step, response = tmp_path / "step.json", tmp_path / "response.json"
    step.write_text(json.dumps(expected))
    response.write_text(json.dumps({**expected, "remaining": ""}, indent=3))
    args = dict(
        receipt=receipt,
        source=source,
        artifact=artifact,
        remaining="Select APAC rows",
        constraints=["preserve_order", "preserve_original"],
        remaining_after_next="",
        expected_step=step,
        response=response,
    )
    if database:
        db = tmp_path / "upstream.sqlite"
        with sqlite3.connect(db) as connection:
            connection.execute("create table unrelated (value text)")
            connection.execute("insert into unrelated values ('bytes, not RPE authentication')")
        args["database"] = db
    return args


def exported(tmp_path, **kwargs):
    from src.workflow.portable_handoff import export_rpe_handoff_bundle

    args = fixture(tmp_path, **kwargs)
    bundle = tmp_path / "handoff.zip"
    result = export_rpe_handoff_bundle(bundle, **args)
    assert result["sha256"] == sha(bundle.read_bytes())
    return args, bundle, result


@pytest.mark.parametrize("database", [False, True])
@pytest.mark.parametrize("bom", [False, True])
def test_roundtrip_is_fresh_checked_draft_and_keeps_original_bytes(tmp_path, database, bom):
    from src.workflow.portable_handoff import import_rpe_handoff_bundle, verify_rpe_handoff_bundle

    args, bundle, result = exported(tmp_path, database=database, bom=bom)
    checked = verify_rpe_handoff_bundle(bundle, trusted_sha256=result["sha256"])
    assert checked["passed"] is True
    with zipfile.ZipFile(bundle) as archive:
        assert len(archive.infolist()) == (9 if database else 7)
        assert archive.read("receipt.json") == args["receipt"].read_bytes()
        assert archive.read("response.json") == args["response"].read_bytes()
        assert all(item.compress_type == zipfile.ZIP_STORED for item in archive.infolist())
    parent = tmp_path / "other-root"
    parent.mkdir()
    fresh = import_rpe_handoff_bundle(
        bundle, trusted_sha256=result["sha256"], workspace_parent=parent
    )
    workspace = Path(fresh["workspace"])
    assert workspace.parent == parent
    assert stat.S_IMODE(workspace.stat().st_mode) == 0o700
    assert fresh["status"] == "ready_for_fresh_host"
    assert fresh["confirmation_required"] is True and fresh["approval_inherited"] is False
    assert not Path(fresh["fresh_db"]).exists()
    assert json.loads(Path(fresh["request_path"]).read_text()) == fresh["request"]
    draft = fresh["request"]["draft"]
    assert draft["capability"] == "tabular.filter"
    assert draft["constraints"] == args["constraints"]
    assert draft["execution"] == {
        **json.loads(args["response"].read_text())["options"],
        "input_path": "artifact.csv",
        "output_path": "continued.csv",
        "encoding": "utf-8-sig" if bom else "utf-8",
        "delimiter": ",",
    }
    fields = {field for row in draft["requirements"] for field in row["fields"]}
    assert fields == {
        "/capability",
        "/constraints",
        *("/execution/" + key for key in draft["execution"]),
    }
    assert draft["unresolved"] == []
    assert (workspace / "receipt.json").read_bytes() == args["receipt"].read_bytes()
    assert (workspace / "artifact.csv").read_bytes() == args["artifact"].read_bytes()
    assert fresh["upstream"]["bundle_sha256"] == result["sha256"]


def test_export_refuses_wrong_source_response_and_overwrite(tmp_path):
    from src.workflow.portable_handoff import export_rpe_handoff_bundle

    args, bundle, _ = exported(tmp_path)
    original = bundle.read_bytes()
    with pytest.raises(FileExistsError):
        export_rpe_handoff_bundle(bundle, **args)
    assert bundle.read_bytes() == original
    args["source"].write_bytes(b"wrong source")
    with pytest.raises(ValueError):
        export_rpe_handoff_bundle(tmp_path / "wrong.zip", **args)
    args["source"].write_bytes(RAW.encode())
    response = json.loads(args["response"].read_text())
    response["options"]["value"] = "EU"
    args["response"].write_text(json.dumps(response))
    with pytest.raises(ValueError, match="reviewed"):
        export_rpe_handoff_bundle(tmp_path / "changed.zip", **args)


@pytest.mark.parametrize(
    "name",
    [
        "../x.csv",
        "x/y.csv",
        "x\\y.csv",
        "CON.csv",
        "com1.csv",
        "artifact.csv",
        "SOURCE.CSV",
        "fresh-host.sqlite",
        "a.CSV ",
        "résultat.csv",
        ".csv",
        "file.txt",
        "next-request.json",
    ],
)
def test_import_rejects_unsafe_output_names_without_workspace(tmp_path, name):
    from src.workflow.portable_handoff import import_rpe_handoff_bundle

    _, bundle, result = exported(tmp_path)
    parent = tmp_path / "workspaces"
    parent.mkdir()
    with pytest.raises(ValueError):
        import_rpe_handoff_bundle(
            bundle, trusted_sha256=result["sha256"], workspace_parent=parent, output_name=name
        )
    assert list(parent.iterdir()) == []


def rewrite(bundle, change):
    with zipfile.ZipFile(bundle) as archive:
        members = [(item, archive.read(item)) for item in archive.infolist()]
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        change(archive, members)
    bundle.write_bytes(out.getvalue())
    return sha(out.getvalue())


@pytest.mark.parametrize(
    "attack",
    [
        "hash",
        "duplicate",
        "traversal",
        "symlink",
        "compression",
        "missing",
        "json_duplicate",
        "packet",
        "extra",
        "changed_step",
    ],
)
def test_verify_rejects_hostile_or_inconsistent_members(tmp_path, attack):
    from src.workflow.portable_handoff import verify_rpe_handoff_bundle

    _, bundle, result = exported(tmp_path)
    if attack == "hash":
        with pytest.raises(ValueError, match="SHA"):
            verify_rpe_handoff_bundle(bundle, trusted_sha256="0" * 64)
        return

    def change(archive, members):
        for info, data in members:
            if attack == "missing" and info.filename == "source.csv":
                continue
            if info.filename == "packet.json" and attack in ("packet", "json_duplicate"):
                doc = json.loads(data)
                doc["remaining"] = "tampered"
                data = json.dumps(doc).encode()
                if attack == "json_duplicate":
                    data = b'{"schema":"duplicate",' + data[1:]
            if info.filename == "expected-step.json" and attack == "changed_step":
                doc = json.loads(data)
                doc["options"]["value"] = "EU"
                data = json.dumps(doc).encode()
            if info.filename == "source.csv":
                if attack == "traversal":
                    info.filename = "../source.csv"
                elif attack == "symlink":
                    info.create_system = 3
                    info.external_attr = (stat.S_IFLNK | 0o777) << 16
                elif attack == "compression":
                    info.compress_type = zipfile.ZIP_DEFLATED
            archive.writestr(info, data)
        if attack in ("extra", "duplicate"):
            archive.writestr("source.csv" if attack == "duplicate" else "unexpected.csv", b"bad")

    if attack == "duplicate":
        with pytest.warns(UserWarning, match="Duplicate name"):
            trusted = rewrite(bundle, change)
    else:
        trusted = rewrite(bundle, change)
    with pytest.raises(ValueError):
        verify_rpe_handoff_bundle(bundle, trusted_sha256=trusted)


def test_crc_and_truncation_checked_even_with_trusted_outer_hash(tmp_path):
    from src.workflow.portable_handoff import verify_rpe_handoff_bundle

    _, bundle, _ = exported(tmp_path)
    raw = bundle.read_bytes()
    with zipfile.ZipFile(bundle) as archive:
        item = archive.getinfo("source.csv")
        offset = item.header_offset + 30 + len(item.filename) + len(item.extra)
    damaged = bytearray(raw)
    damaged[offset] ^= 1
    for data in (bytes(damaged), raw[:-10]):
        bundle.write_bytes(data)
        with pytest.raises(ValueError):
            verify_rpe_handoff_bundle(bundle, trusted_sha256=sha(data))


@pytest.mark.parametrize(
    "input_name",
    [
        "receipt",
        "source",
        "artifact",
        "expected_step",
        "response",
    ],
)
def test_external_symlink_inputs_are_refused(tmp_path, input_name):
    from src.workflow.portable_handoff import export_rpe_handoff_bundle

    args = fixture(tmp_path)
    alias = tmp_path / ("alias-" + args[input_name].name)
    alias.symlink_to(args[input_name])
    args[input_name] = alias
    with pytest.raises(ValueError, match="symlink"):
        export_rpe_handoff_bundle(tmp_path / "handoff.zip", **args)


def test_parent_symlink_and_partial_import_leave_no_ready_workspace(tmp_path, monkeypatch):
    from src.workflow import portable_handoff as portable

    _, bundle, result = exported(tmp_path)
    parent = tmp_path / "parent"
    parent.mkdir()
    alias = tmp_path / "parent-link"
    alias.symlink_to(parent, target_is_directory=True)
    with pytest.raises(ValueError, match="symlink"):
        portable.import_rpe_handoff_bundle(
            bundle, trusted_sha256=result["sha256"], workspace_parent=alias
        )
    original = Path.write_bytes

    def fail(path, data):
        if path.name == "next-request.json":
            raise OSError("injected write failure")
        return original(path, data)

    monkeypatch.setattr(Path, "write_bytes", fail)
    with pytest.raises(OSError, match="injected"):
        portable.import_rpe_handoff_bundle(
            bundle, trusted_sha256=result["sha256"], workspace_parent=parent
        )
    assert list(parent.iterdir()) == []


def test_limits_and_required_path_json(tmp_path):
    from src.workflow import portable_handoff as portable

    args = fixture(tmp_path)
    args["response"].write_bytes(b" " * 65537)
    with pytest.raises(ValueError):
        portable.export_rpe_handoff_bundle(tmp_path / "large.zip", **args)
    args["response"] = {"capability": "tabular.filter"}
    with pytest.raises((TypeError, ValueError)):
        portable.export_rpe_handoff_bundle(tmp_path / "mapping.zip", **args)


def test_receipt_paths_are_never_read_and_old_draft_is_not_copied(tmp_path, monkeypatch):
    from src.workflow import portable_handoff as portable

    args, bundle, result = exported(tmp_path)
    # Existing fixture includes /original paths; unrelated draft metadata is permitted evidence.
    original = os.open

    def no_old_path(path, *positional, **kwargs):
        if str(path).startswith("/original/"):
            pytest.fail("receipt path was followed")
        return original(path, *positional, **kwargs)

    monkeypatch.setattr(os, "open", no_old_path)
    portable.verify_rpe_handoff_bundle(bundle, trusted_sha256=result["sha256"])
    result = portable.import_rpe_handoff_bundle(
        bundle, trusted_sha256=result["sha256"], workspace_parent=tmp_path
    )
    assert (
        result["request"]["draft"]["capability"]
        != json.loads(args["receipt"].read_text())["proposal"]["draft"]["capability"]
    )


def test_export_publication_failure_removes_its_own_link_and_staging(tmp_path, monkeypatch):
    from src.workflow import portable_handoff as portable

    args = fixture(tmp_path)

    def fail(_path):
        raise OSError("injected directory fsync failure")

    monkeypatch.setattr(portable, "_fsync_directory", fail)
    destination = tmp_path / "failed.zip"
    with pytest.raises(OSError, match="injected"):
        portable.export_rpe_handoff_bundle(destination, **args)
    assert not destination.exists()
    assert not list(tmp_path.glob(".uaek-bundle-*"))


def test_rehashed_manifest_still_requires_original_evidence_and_checked_step(tmp_path):
    from src.workflow.portable_handoff import verify_rpe_handoff_bundle

    _, bundle, _ = exported(tmp_path)

    def change(archive, members):
        data = {info.filename: raw for info, raw in members}
        expected = json.loads(data["expected-step.json"])
        expected["options"]["value"] = "EU"
        data["expected-step.json"] = json.dumps(expected).encode()
        manifest = json.loads(data["manifest.json"])
        for name in manifest["members"]:
            manifest["members"][name] = {"sha256": sha(data[name]), "size": len(data[name])}
        data["manifest.json"] = json.dumps(manifest).encode()
        for name, raw in data.items():
            archive.writestr(name, raw)

    trusted = rewrite(bundle, change)
    with pytest.raises(ValueError, match="reviewed"):
        verify_rpe_handoff_bundle(bundle, trusted_sha256=trusted)


def test_inputs_are_frozen_before_the_gate_even_if_original_paths_change(tmp_path, monkeypatch):
    from src.workflow import portable_handoff as portable

    args = fixture(tmp_path)
    expected_source = args["source"].read_bytes()
    gate = portable.create_rpe_handoff

    def change_original(*positional, **kwargs):
        args["source"].write_bytes(b"changed after capture")
        return gate(*positional, **kwargs)

    monkeypatch.setattr(portable, "create_rpe_handoff", change_original)
    destination = tmp_path / "frozen.zip"
    result = portable.export_rpe_handoff_bundle(destination, **args)
    with zipfile.ZipFile(destination) as archive:
        assert archive.read("source.csv") == expected_source
    assert portable.verify_rpe_handoff_bundle(destination, trusted_sha256=result["sha256"])[
        "passed"
    ]


@pytest.mark.parametrize(
    "role,limit",
    [
        ("receipt", 8 * 1024 * 1024),
        ("source", 16 * 1024 * 1024),
        ("artifact", 16 * 1024 * 1024),
        ("expected_step", 65536),
        ("response", 65536),
        ("database", 64 * 1024 * 1024),
    ],
)
def test_export_checks_each_input_bound_before_validation(tmp_path, role, limit):
    from src.workflow.portable_handoff import export_rpe_handoff_bundle

    args = fixture(tmp_path)
    if role == "database":
        args[role] = tmp_path / "huge.sqlite"
    with args[role].open("wb") as stream:
        stream.truncate(limit + 1)
    with pytest.raises(ValueError, match="at most"):
        export_rpe_handoff_bundle(tmp_path / "oversize.zip", **args)
    assert not (tmp_path / "oversize.zip").exists()


def test_outer_archive_bound_and_bad_digest_fail_before_workspace_creation(tmp_path):
    from src.workflow.portable_handoff import import_rpe_handoff_bundle

    huge = tmp_path / "huge.zip"
    with huge.open("wb") as stream:
        stream.truncate(129 * 1024 * 1024 + 1)
    parent = tmp_path / "fresh-root"
    parent.mkdir()
    for trusted, message in [("a" * 64, "at most"), ("bad", "SHA-256")]:
        with pytest.raises(ValueError, match=message):
            import_rpe_handoff_bundle(huge, trusted_sha256=trusted, workspace_parent=parent)
    assert list(parent.iterdir()) == []


def test_changed_external_input_during_read_is_rejected(tmp_path, monkeypatch):
    from src.workflow.portable_handoff import export_rpe_handoff_bundle

    args = fixture(tmp_path)
    original = os.fstat
    changed = False

    def mutate(descriptor):
        nonlocal changed
        result = original(descriptor)
        if not changed:
            changed = True
            os.utime(args["receipt"], ns=(result.st_atime_ns, result.st_mtime_ns + 1_000_000))
        return result

    monkeypatch.setattr(os, "fstat", mutate)
    with pytest.raises(ValueError, match="changed"):
        export_rpe_handoff_bundle(tmp_path / "mutated.zip", **args)
    assert not (tmp_path / "mutated.zip").exists()


def test_old_approval_metadata_is_preserved_only_as_inert_receipt(tmp_path):
    from src.evidence.common import stable_digest
    from src.workflow.portable_handoff import (
        export_rpe_handoff_bundle,
        import_rpe_handoff_bundle,
    )

    args = fixture(tmp_path)
    receipt = json.loads(args["receipt"].read_text())
    receipt["proposal"]["draft"].update(
        approval=True, execution={"input_path": "/original/private.csv", "output_path": "old.csv"}
    )
    proposal = {
        key: value
        for key, value in receipt["proposal"].items()
        if key not in {"proposal_id", "proposal_sha256"}
    }
    digest = stable_digest(proposal)
    receipt["proposal"].update(proposal_id=digest, proposal_sha256=digest)
    receipt.update(proposal_id=digest, digest=digest)
    receipt["execution_result"]["proposal_id"] = digest
    args["receipt"].write_text(json.dumps(receipt))
    destination = tmp_path / "inert.zip"
    exported = export_rpe_handoff_bundle(destination, **args)
    fresh = import_rpe_handoff_bundle(
        destination, trusted_sha256=exported["sha256"], workspace_parent=tmp_path
    )
    assert "approval" not in fresh["request"]["draft"]
    assert fresh["request"]["draft"]["execution"]["output_path"] == "continued.csv"
    assert fresh["approval_inherited"] is False
    assert json.loads((Path(fresh["workspace"]) / "receipt.json").read_text()) == receipt


def test_imported_snapshot_is_readonly_evidence_without_creating_fresh_db(tmp_path):
    from src.workflow.portable_handoff import import_rpe_handoff_bundle

    _, bundle, result = exported(tmp_path, database=True)
    fresh = import_rpe_handoff_bundle(
        bundle, trusted_sha256=result["sha256"], workspace_parent=tmp_path
    )
    snapshot = Path(fresh["workspace"]) / "snapshot.sqlite"
    assert stat.S_IMODE(snapshot.stat().st_mode) & 0o222 == 0
    assert stat.S_IMODE(snapshot.stat().st_mode) & 0o400
    assert not Path(fresh["fresh_db"]).exists()


def test_snapshot_readonly_failure_cleans_only_new_workspace(tmp_path, monkeypatch):
    from src.workflow.portable_handoff import import_rpe_handoff_bundle

    _, bundle, result = exported(tmp_path, database=True)
    parent = tmp_path / "parent"
    parent.mkdir()
    existing = parent / "existing"
    existing.mkdir()
    marker = existing / "keep"
    marker.write_bytes(b"untouched")
    chmod = os.chmod

    def fail(path, mode, *args, **kwargs):
        if Path(path).name == "snapshot.sqlite":
            raise OSError("injected readonly failure")
        return chmod(path, mode, *args, **kwargs)

    monkeypatch.setattr(os, "chmod", fail)
    with pytest.raises(OSError, match="readonly"):
        import_rpe_handoff_bundle(bundle, trusted_sha256=result["sha256"], workspace_parent=parent)
    assert list(parent.iterdir()) == [existing]
    assert marker.read_bytes() == b"untouched"


@pytest.mark.parametrize("forged_count", [False, True])
def test_zip_metadata_limits_are_checked_before_constructing_zipfile(
    tmp_path, monkeypatch, forged_count
):
    import struct

    from src.workflow import portable_handoff as portable

    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        for index in range(1000):
            archive.writestr(f"empty-{index}.csv", b"")
    raw = bytearray(output.getvalue())
    if forged_count:
        struct.pack_into("<HH", raw, len(raw) - 22 + 8, 7, 7)
    bundle = tmp_path / "too-many.zip"
    bundle.write_bytes(raw)

    def forbidden(*args, **kwargs):
        pytest.fail("ZipFile constructed before rejecting unbounded central metadata")

    monkeypatch.setattr(portable.zipfile, "ZipFile", forbidden)
    with pytest.raises(ValueError):
        portable.verify_rpe_handoff_bundle(bundle, trusted_sha256=sha(raw))


@pytest.mark.parametrize("invalid", ["comment", "trailing", "prefix", "multidisk", "zip64"])
def test_fixed_zip_envelope_rejects_unsupported_variants_before_parser(
    tmp_path, monkeypatch, invalid
):
    import struct

    from src.workflow import portable_handoff as portable

    _, bundle, _ = exported(tmp_path)
    raw = bytearray(bundle.read_bytes())
    if invalid == "comment":
        struct.pack_into("<H", raw, len(raw) - 2, 1)
        raw += b"x"
    elif invalid == "trailing":
        raw += b"trailing"
    elif invalid == "prefix":
        raw = bytearray(b"prefix") + raw
    elif invalid == "multidisk":
        struct.pack_into("<H", raw, len(raw) - 22 + 4, 1)
    else:
        struct.pack_into("<L", raw, len(raw) - 22 + 12, 0xFFFFFFFF)
    bundle.write_bytes(raw)

    def forbidden(*args, **kwargs):
        pytest.fail("unsupported ZIP envelope reached ZipFile")

    monkeypatch.setattr(portable.zipfile, "ZipFile", forbidden)
    with pytest.raises(ValueError):
        portable.verify_rpe_handoff_bundle(bundle, trusted_sha256=sha(raw))


@pytest.mark.parametrize(
    "variant",
    [
        "forced_local_zip64",
        "central_version20",
        "both_versions20",
        "size_sentinel",
        "local_extra_only",
        "central_extra",
    ],
)
def test_fixed_members_reject_local_zip64_and_extra_fields(tmp_path, variant):
    import struct

    from src.workflow.portable_handoff import verify_rpe_handoff_bundle

    _, bundle, _ = exported(tmp_path)
    with zipfile.ZipFile(bundle) as original:
        members = [(item.filename, original.read(item)) for item in original.infolist()]
    output = io.BytesIO()
    force = variant not in ("size_sentinel", "central_extra")
    with zipfile.ZipFile(output, "w") as archive:
        for name, data in members:
            info = zipfile.ZipInfo(name)
            if variant == "central_extra":
                info.extra = b"\xfe\xca\x00\x00"
            if force:
                with archive.open(info, "w", force_zip64=True) as stream:
                    stream.write(data)
            else:
                archive.writestr(info, data)
    raw = bytearray(output.getvalue())
    with zipfile.ZipFile(io.BytesIO(raw)) as archive:
        entries = archive.infolist()
    if variant in ("central_version20", "both_versions20", "local_extra_only"):
        central = struct.unpack_from("<L", raw, len(raw) - 22 + 16)[0]
        for info in entries:
            struct.pack_into("<H", raw, central + 6, 20)
            name_size, extra_size, comment_size = struct.unpack_from("<HHH", raw, central + 28)
            central += 46 + name_size + extra_size + comment_size
            if variant in ("both_versions20", "local_extra_only"):
                struct.pack_into("<H", raw, info.header_offset + 4, 20)
            if variant == "local_extra_only":
                struct.pack_into(
                    "<LL", raw, info.header_offset + 18, info.compress_size, info.file_size
                )
    if variant == "size_sentinel":
        struct.pack_into("<LL", raw, entries[0].header_offset + 18, 0xFFFFFFFF, 0xFFFFFFFF)
    bundle.write_bytes(raw)
    with pytest.raises(ValueError):
        verify_rpe_handoff_bundle(bundle, trusted_sha256=sha(raw))
