"""Compare a dataset with the previous run's, row by row."""
import hashlib
import json
from typing import Any


def canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def identity(row: dict, key: list[str]) -> str:
    if key:
        return canonical([row.get(k) for k in key])
    return hashlib.sha256(canonical(row).encode()).hexdigest()


def compare(previous: list[dict] | None, current: list[dict], key: list[str]) -> dict:
    """{'first': True} for a first run, otherwise added, removed, changed (with old and new values) and the
    number unchanged. Rows are matched by their key fields, or by their whole content without a key."""
    if previous is None:
        return {"first": True, "rows": len(current)}
    before = {identity(r, key): r for r in previous}
    after = {identity(r, key): r for r in current}
    changed = []
    for k in before.keys() & after.keys():
        diff = {f: [before[k].get(f), after[k].get(f)] for f in sorted(set(before[k]) | set(after[k]))
                if canonical(before[k].get(f)) != canonical(after[k].get(f))}
        if diff:
            changed.append({"key": json.loads(k) if key else None, "fields": diff})
    added = [after[k] for k in after.keys() - before.keys()]
    removed = [before[k] for k in before.keys() - after.keys()]
    return {"added": added[:100], "removed": removed[:100], "changed": changed[:100],
            "counts": {"added": len(added), "removed": len(removed), "changed": len(changed),
                       "unchanged": len(before.keys() & after.keys()) - len(changed)}}


def summary(changes: dict) -> str:
    if changes.get("first"):
        return f"first run: {changes['rows']} row(s)"
    c = changes["counts"]
    if not (c["added"] or c["removed"] or c["changed"]):
        return "no changes"
    return ", ".join(f"{c[k]} {k}" for k in ("added", "removed", "changed") if c[k])
