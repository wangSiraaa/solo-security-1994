"""Capture fictional municipal inventory files and verify staged local copies."""

import argparse
import hashlib
import json
from pathlib import Path


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def fingerprint(content):
    return hashlib.sha256(content.encode()).hexdigest()


def snapshot(root, store, label):
    root = root.resolve()
    contents = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise ValueError(f"unexpected link: {path.relative_to(root)}")
        if path.is_file():
            contents[path.relative_to(root).as_posix()] = path.read_text(encoding="utf-8")
    if not contents:
        raise ValueError("snapshot requires a file")
    checksums = {name: fingerprint(content) for name, content in contents.items()}
    subject = {"label": label, "checksums": checksums}
    reference = fingerprint(canonical(subject))
    store.mkdir(parents=True, exist_ok=True)
    destination = store / (reference + ".json")
    if not destination.exists():
        destination.write_text(canonical({**subject, "contents": contents}) + "\n", encoding="utf-8")
    return {"snapshot": reference, **subject}


def load(store, reference):
    if len(reference) != 64 or any(c not in "0123456789abcdef" for c in reference):
        raise ValueError("invalid snapshot ID")
    value = json.loads((store / (reference + ".json")).read_text(encoding="utf-8"))
    subject = {"label": value["label"], "checksums": value["checksums"]}
    if fingerprint(canonical(subject)) != reference:
        raise ValueError("snapshot metadata does not match its ID")
    return value


def verify(value):
    return {
        name: name in value["contents"] and fingerprint(value["contents"][name]) == expected
        for name, expected in value["checksums"].items()
    }


def stage(value, destination):
    matches = verify(value)
    if not all(matches.values()):
        raise ValueError("unverified snapshot")
    claims = []
    for name in matches:
        relative = Path(name)
        if relative.is_absolute() or ".." in relative.parts:
            raise ValueError("unsafe staged path")
        claims.append((relative, value["contents"][name]))
    destination.mkdir(parents=True, exist_ok=False)
    for relative, content in claims:
        path = destination / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    return sorted(matches)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--store", type=Path, default=Path(".snapshots"))
    subparsers = parser.add_subparsers(dest="operation", required=True)
    create = subparsers.add_parser("capture")
    create.add_argument("source", type=Path)
    create.add_argument("label")
    check = subparsers.add_parser("verify")
    check.add_argument("snapshot")
    restore = subparsers.add_parser("stage")
    restore.add_argument("snapshot")
    restore.add_argument("destination", type=Path)
    args = parser.parse_args()
    if args.operation == "capture":
        result = snapshot(args.source, args.store, args.label)
    else:
        value = load(args.store, args.snapshot)
        if args.operation == "verify":
            result = verify(value)
        else:
            result = {"staged": stage(value, args.destination)}
    print(canonical(result))


if __name__ == "__main__":
    main()
