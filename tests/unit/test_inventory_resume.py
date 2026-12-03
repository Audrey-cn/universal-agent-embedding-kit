"""The release-inventory CLI may retry only the typed RPE lock-busy result."""

import hashlib
import json

import pytest
from click.testing import CliRunner

from src.cli import main
from src.workflow import inventory_resume

SCHEMA = "rpe.inventory-rehearsal-resume/v1"
TERMINAL = b'{"status":"passed","cleanup_complete":true}\n'
HASH = hashlib.sha256(TERMINAL).hexdigest()

# A real coordinator subprocess, selected by explicit path including spaces.
# Each numbered attempt reads the next predeclared pair of stdout and exit status.
PROGRAM = """
import json, sys
from pathlib import Path

receipt = Path(sys.argv[2])
assert sys.argv[1] == '--resume' and sys.argv[3:] == ['--resume-json']
calls = Path(__file__).with_name('calls.jsonl')
with calls.open('a') as stream:
    print(json.dumps(str(receipt)), file=stream)
i = len(calls.read_text().splitlines()) - 1
steps = json.loads(Path(__file__).with_name('steps.json').read_bytes())
exit_code, stdout, stderr = steps[i]
print(stdout)
print(stderr, file=sys.stderr)
sys.exit(exit_code)
"""


def step(code, status=None, *, stderr="", **fields):
    return [code, json.dumps({"schema": SCHEMA, "status": status, **fields}), stderr]


def invoke(root, steps, *options, receipt_data=TERMINAL):
    script = root / "explicit RPE coordinator.py"
    script.write_text(PROGRAM)
    (root / "steps.json").write_text(json.dumps(steps))
    receipt = root / "original receipt.json"
    receipt.write_bytes(receipt_data)
    result = CliRunner().invoke(
        main,
        [
            "release-inventory",
            "resume",
            "--receipt",
            str(receipt),
            "--rpe-script",
            str(script),
            *options,
        ],
    )
    calls = (root / "calls.jsonl").read_text().splitlines()
    assert all(json.loads(line) == str(receipt.resolve()) for line in calls)
    body = json.loads(result.output)
    assert body["schema"] == "uaek.release-inventory-resume/v1"
    assert body["attempts"] == len(calls)
    assert body["busy_retries"] == len(calls) - 1
    assert body["elapsed_seconds"] >= 0
    return result.exit_code, body


@pytest.mark.parametrize("status,busy_count", [("accepted", 0), ("already_accepted", 2)])
def test_verified_result_and_attempt_counts(tmp_path, monkeypatch, status, busy_count):
    sleeps = []
    monkeypatch.setattr(inventory_resume.time, "sleep", sleeps.append)
    steps = [step(75, "busy", message="lock occupied")] * busy_count
    code, body = invoke(tmp_path, [*steps, step(0, status, receipt_sha256=HASH)])
    assert (code, body["status"], body["receipt_sha256"]) == (0, status, HASH)
    assert body["attempts"] == busy_count + 1
    assert sleeps == [0.5, 1.0][:busy_count]


def test_busy_exhausts_without_an_extra_call_or_sleep(tmp_path, monkeypatch):
    sleeps = []
    monkeypatch.setattr(inventory_resume.time, "sleep", sleeps.append)
    code, body = invoke(tmp_path, [step(75, "busy")] * 8)
    assert (code, body["status"], body["attempts"]) == (75, "busy_exhausted", 8)
    assert sleeps == [0.5, 1.0, 2.0, 4.0, 4.0, 4.0, 4.0]


def test_one_busy_attempt_with_no_retry_budget(tmp_path):
    code, body = invoke(tmp_path, [step(75, "busy")], "--max-attempts", "1")
    assert (code, body["status"], body["busy_retries"]) == (75, "busy_exhausted", 0)


@pytest.mark.parametrize(
    "reply",
    [
        step(1, "busy"),
        step(0, "busy"),
        step(75, "error"),
        step(75, "busy", schema="different/v1"),
        [75, "another coordinator holds this evidence directory", ""],
        [75, '{"schema":"' + SCHEMA + '","status":"error","status":"busy"}', ""],
        [75, step(75, "busy")[1] + '\n{"extra":true}', ""],
        step(1, "accepted", receipt_sha256=HASH),
    ],
)
def test_unknown_or_mismatched_reply_never_retries(tmp_path, reply):
    code, body = invoke(tmp_path, [reply])
    assert (code, body["status"], body["attempts"], body["rpe_exit_code"]) == (
        1,
        "error",
        1,
        reply[0],
    )
    assert body["error"]


def test_ordinary_error_after_busy_stops_with_child_diagnostics(tmp_path):
    code, body = invoke(
        tmp_path,
        [
            step(75, "busy"),
            step(1, "error", message="timed out reading GitHub", stderr="transport detail"),
        ],
        "--retry-delay-seconds",
        "0",
    )
    assert (code, body["attempts"], body["busy_retries"]) == (1, 2, 1)
    assert "timed out reading GitHub" in body["error"]
    assert body["rpe_stderr"] == "transport detail"


def test_cannot_start_second_attempt_does_not_report_previous_exit_code(tmp_path, monkeypatch):
    calls = []

    def start(argv, **kwargs):
        calls.append(argv)
        if len(calls) == 1:
            return inventory_resume.subprocess.CompletedProcess(
                argv, 75, stdout=step(75, "busy")[1].encode(), stderr=b""
            )
        raise OSError("cannot start RPE")

    monkeypatch.setattr(inventory_resume.subprocess, "run", start)
    body = inventory_resume.resume_release_inventory(
        tmp_path / "receipt.json", tmp_path / "rpe.py", retry_delay_seconds=0
    )
    assert len(calls) == body["attempts"] == 2 and body["busy_retries"] == 1
    assert body["status"] == "error" and body["rpe_exit_code"] is None
    assert body["error"] == "cannot start RPE"


@pytest.mark.parametrize(
    "raw,reported",
    [
        (TERMINAL, "0" * 64),
        (TERMINAL, None),
        (TERMINAL.rstrip(), HASH),
        (b'{"status":"failed","cleanup_complete":true}', "self"),
        (b'{"status":"passed","cleanup_complete":false}', "self"),
        (b'{"status":"passed","cleanup_complete":1}', "self"),
    ],
)
def test_success_requires_matching_bytes_and_terminal_cleanup(tmp_path, raw, reported):
    digest = hashlib.sha256(raw).hexdigest() if reported == "self" else reported
    code, body = invoke(tmp_path, [step(0, "accepted", receipt_sha256=digest)], receipt_data=raw)
    assert (code, body["status"], body["attempts"]) == (1, "error", 1)
    assert "receipt_sha256" not in body


@pytest.mark.parametrize(
    "options",
    [
        ["--max-attempts", "0"],
        ["--max-attempts", "33"],
        ["--retry-delay-seconds", "-1"],
        ["--retry-delay-seconds", "nan"],
        ["--retry-delay-seconds", "inf"],
    ],
)
def test_invalid_retry_parameters_do_not_launch_rpe(tmp_path, options):
    script = tmp_path / "should not run.py"
    marker = tmp_path / "called"
    script.write_text(f"from pathlib import Path\nPath({str(marker)!r}).touch()")
    result = CliRunner().invoke(
        main,
        [
            "release-inventory",
            "resume",
            "--rpe-script",
            str(script),
            "--receipt",
            str(tmp_path / "r"),
            *options,
        ],
    )
    assert result.exit_code != 0
    assert not marker.exists()
