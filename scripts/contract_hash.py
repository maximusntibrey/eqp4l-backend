"""Contract-sync guard (X12.1): hash of the published OpenAPI contract.

The backend publishes docs/api/openapi.yaml and, next to it, docs/api/openapi.sha256 (the hash of that file).
The check command fails when the two differ, so the contract can never change without a deliberate hash update
(`python scripts/contract_hash.py --write`). The frontend keeps its own copy of the contract and of this hash
file, updated only by its "sync contract" step; it compares its copy against the published hash. Neither
project reads the other's folder: to compare two copies by hand, pass the other file explicitly:

    python scripts/contract_hash.py --against /path/to/other/openapi.yaml

The hash ignores line endings (CRLF and LF give the same value), so a Windows checkout does not cause drift.
"""

import argparse
import hashlib
import sys
from pathlib import Path

CONTRACT = Path(__file__).resolve().parent.parent / "docs" / "api" / "openapi.yaml"
HASH_FILE = CONTRACT.with_suffix(".sha256")


def contract_hash(path: Path) -> str:
    """SHA-256 (hex) of the file with CRLF and CR line endings turned into LF."""
    text = path.read_bytes().replace(b"\r\n", b"\n").replace(b"\r", b"\n")
    return hashlib.sha256(text).hexdigest()


def published_hash(path: Path = HASH_FILE) -> str:
    """The first word of the hash file, or an empty string when the file is missing."""
    if not path.is_file():
        return ""
    words = path.read_text(encoding="utf-8").split()
    return words[0] if words else ""


def write_hash(contract: Path = CONTRACT, target: Path = HASH_FILE) -> str:
    digest = contract_hash(contract)
    target.write_text(f"{digest}  {contract.name}\n", encoding="utf-8", newline="\n")
    return digest


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    parser.add_argument("--write", action="store_true", help="write docs/api/openapi.sha256")
    parser.add_argument("--against", type=Path, help="another copy of the contract to compare with")
    args = parser.parse_args(argv)
    if args.write:
        print(write_hash())
        return 0
    mine = contract_hash(CONTRACT)
    if args.against is not None:
        other = contract_hash(args.against)
        print(f"backend  {mine}\nother    {other}")
        return 0 if mine == other else 1
    if published_hash() != mine:
        print(f"openapi.yaml changed without a hash update.\nfile      {mine}\npublished {published_hash()}")
        print("Run: python scripts/contract_hash.py --write (a deliberate, owner-approved contract change).")
        return 1
    print(mine)
    return 0


if __name__ == "__main__":
    sys.exit(main())
