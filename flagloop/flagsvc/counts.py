"""Generation log and counts (PROJECT.md §7.2).

flagsvc appends one JSON line per minted flag; the worker summarizes the log
and syncs `flags_generated` / `flag_actors` per challenge to DynamoDB.
"""

import json
import threading
from pathlib import Path

_lock = threading.Lock()


def record(log_path: Path, challenge_id: str, actor: str, ts: int) -> None:
    line = json.dumps({"challenge_id": challenge_id, "actor": actor, "ts": ts})
    with _lock, log_path.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def summarize(log_path: Path) -> dict[str, dict[str, int]]:
    """{challenge_id: {"flags_generated": n, "flag_actors": distinct actors}}"""
    generated: dict[str, int] = {}
    actors: dict[str, set[str]] = {}
    if not log_path.exists():
        return {}
    for line in log_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        event = json.loads(line)
        cid = event["challenge_id"]
        generated[cid] = generated.get(cid, 0) + 1
        actors.setdefault(cid, set()).add(event["actor"])
    return {cid: {"flags_generated": n, "flag_actors": len(actors[cid])} for cid, n in generated.items()}
