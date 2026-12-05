"""X12.1: the contract-sync guard. docs/api/openapi.yaml may not change without a hash update, and the hash is
the value the frontend compares its copy against. Line endings never cause drift."""

import importlib.util
import subprocess
import sys
from pathlib import Path
from types import ModuleType

import pytest

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "contract_hash.py"


def load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("contract_hash", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


guard = load()


def test_the_published_hash_matches_the_contract() -> None:
    """Drift fails the check: change openapi.yaml, run `python scripts/contract_hash.py --write`."""
    assert guard.HASH_FILE.is_file(), "docs/api/openapi.sha256 is missing"
    assert guard.published_hash() == guard.contract_hash(guard.CONTRACT), (
        "docs/api/openapi.yaml changed without a hash update"
    )


def test_the_hash_file_format_is_one_hex_digest_and_the_file_name() -> None:
    line = guard.HASH_FILE.read_text(encoding="utf-8").strip()
    digest, name = line.split()
    assert len(digest) == 64 and set(digest) <= set("0123456789abcdef") and name == "openapi.yaml"
    assert "\r" not in guard.HASH_FILE.read_text(encoding="utf-8")


def test_line_endings_do_not_change_the_hash(tmp_path: Path) -> None:
    lf, crlf, cr = tmp_path / "lf.yaml", tmp_path / "crlf.yaml", tmp_path / "cr.yaml"
    lf.write_bytes(b"a: 1\nb: 2\n")
    crlf.write_bytes(b"a: 1\r\nb: 2\r\n")
    cr.write_bytes(b"a: 1\rb: 2\r")
    assert guard.contract_hash(lf) == guard.contract_hash(crlf) == guard.contract_hash(cr)


@pytest.mark.parametrize("edit", [b"a: 2\nb: 2\n", b"a: 1\nb: 2", b"a: 1\nb: 2\n\n", b" a: 1\nb: 2\n"])
def test_any_other_change_changes_the_hash(tmp_path: Path, edit: bytes) -> None:
    base, changed = tmp_path / "base.yaml", tmp_path / "changed.yaml"
    base.write_bytes(b"a: 1\nb: 2\n")
    changed.write_bytes(edit)
    assert guard.contract_hash(base) != guard.contract_hash(changed)


def test_write_hash_then_the_guard_passes_and_a_later_edit_is_caught(tmp_path: Path) -> None:
    contract, target = tmp_path / "openapi.yaml", tmp_path / "openapi.sha256"
    contract.write_bytes(b"openapi: 3.0.3\n")
    digest = guard.write_hash(contract, target)
    assert guard.published_hash(target) == digest == guard.contract_hash(contract)
    contract.write_bytes(b"openapi: 3.0.4\n")
    assert guard.published_hash(target) != guard.contract_hash(contract)


def test_a_missing_or_empty_hash_file_counts_as_drift(tmp_path: Path) -> None:
    assert guard.published_hash(tmp_path / "none.sha256") == ""
    empty = tmp_path / "empty.sha256"
    empty.write_text("", encoding="utf-8")
    assert guard.published_hash(empty) == ""


def run(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(  # noqa: S603 (fixed interpreter and script, test-controlled arguments)
        [sys.executable, "-I", str(SCRIPT), *args], capture_output=True, text=True, check=False, timeout=60
    )


def test_the_command_line_check_passes_on_the_published_contract() -> None:
    result = run()
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip() == guard.published_hash()


def test_comparing_against_another_copy(tmp_path: Path) -> None:
    same, other = tmp_path / "same.yaml", tmp_path / "other.yaml"
    lf = guard.CONTRACT.read_bytes().replace(b"\r\n", b"\n")
    same.write_bytes(lf.replace(b"\n", b"\r\n"))  # a Windows checkout of the same file
    other.write_bytes(guard.CONTRACT.read_bytes() + b"# drift\n")
    assert run("--against", str(same)).returncode == 0
    drifted = run("--against", str(other))
    assert drifted.returncode == 1 and "other" in drifted.stdout


def test_the_check_command_runs_this_guard() -> None:
    """The guard is a test and check.sh runs the whole suite: a drift cannot pass the check command."""
    assert "pytest" in (ROOT / "scripts" / "check.sh").read_text(encoding="utf-8")
