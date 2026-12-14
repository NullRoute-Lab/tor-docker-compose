"""Keep a private full pool and render a small set for normal client bootstraps."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time

from refresh_bridges import bridge, exchange, locked, replace_bridges, RefreshError

DAY = 86400
CAP = 12


def identity(row):
    fields = row.split()
    i = 1 if ":" in fields[0] else 2
    if len(fields) > i and re.fullmatch("[a-fA-F0-9]{40}", fields[i]):
        return hashlib.sha256(fields[i].upper().encode()).hexdigest()


def observe(scores, health, now):
    # A failed request doesn't identify a bad bridge. Never charge the whole
    # configured set for an outage, a blocked test origin or an unknown circuit.
    for probe in health.get("probes", {}).values():
        key = probe.get("guard_sha256")
        stamp = probe.get("checked", 0)
        if not key or not probe.get("ok") or not 0 <= now - stamp <= 600:
            continue
        score = scores.setdefault(key, {})
        if stamp <= score.get("seen", 0):
            continue
        ms = probe["latency_ms"]
        # Speed is usually measured on a separate SOCKS circuit. Its backend
        # rate cannot be assigned to this guard without independent evidence.
        rate = probe.get("speed_bps") if probe.get("speed_guard_sha256") == key else 0
        score.update(seen=stamp, hits=min(score.get("hits", 0) + 1, 16),
                     ms=(score.get("ms", ms) * 3 + ms) / 4,
                     speed=rate or 0)
    return {k: v for k, v in scores.items() if now - v["seen"] < DAY * 7}


def choose(rows, previous, scores, salt, epoch):
    def rank(row):
        s = scores.get(identity(row))
        if s:
            value = (min(s["hits"], 8) * 1000 - min(s["ms"], 5000)
                     + min(1000, s["speed"] / 128))
            return (0, -value)
        return (1, hashlib.sha256(f"{salt}/{epoch}/{row}".encode()).digest())
    ordered = sorted(dict.fromkeys(rows), key=rank)
    known = [r for r in ordered if identity(r) in scores]
    # Keep a stable emergency set and rotate only two slots per day.
    stable = list(dict.fromkeys(known + [r for r in previous if r in rows]))
    return list(dict.fromkeys(stable[:CAP-2] + ordered))[:CAP]


def read_health(container):
    status = subprocess.run(["docker", "exec", container, "cat", "/run/multitor-health.json"],
                            capture_output=True, timeout=12, check=True)
    data = json.loads(status.stdout)
    if abs(time.time() - data["updated"]) > 180:
        raise RefreshError("stale health snapshot")
    return data


def write_json(path, value):
    tmp = path.with_suffix(".tmp")
    with tmp.open("w") as f:
        json.dump(value, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def verify_all(directory, image):
    # Keep the candidates off command lines and Docker logs.
    files = sorted(directory.glob("*.cfg"))
    if not files or any(f.is_symlink() or not f.is_file() for f in files):
        raise RefreshError("unsafe selection")
    data = subprocess.run(["tar", "-C", directory, "-cf", "-", "--", *[p.name for p in files]],
                          stdout=subprocess.PIPE, check=True).stdout
    subprocess.run(["docker", "run", "--rm", "--pull=never", "--network=none", "-i",
                    "--entrypoint", "sh", image, "-ec",
                    'cd /tmp; tar xf -; for f in *.cfg; do tor --verify-config -f "$f" '
                    '--DataDirectory /tmp/data >/dev/null 2>&1; done'],
                   input=data, timeout=150, check=True)


def select(root, image, health):
    now = int(time.time())
    path = root / "selection.json"
    state = json.loads(path.read_text()) if path.exists() else {"salt": os.urandom(16).hex()}
    scores = state["scores"] = observe(state.get("scores", {}), health, now)
    parent = root / "multitor/templates"
    target = parent / "tor"
    pool = root / "pool/tor"
    epoch = now // DAY
    changed = False
    with locked(pool.parent), locked(parent), tempfile.TemporaryDirectory(dir=parent) as tmp:
        staged = Path(tmp) / "tor"
        staged.mkdir()
        for source in sorted(pool.glob("*.cfg")):
            if source.is_symlink() or not source.is_file():
                raise RefreshError("unsafe template")
            current = target / source.name
            old = current.read_text() if current.exists() else ""
            text = source.read_text()
            rows = [r for line in text.splitlines() if (r := bridge(line))]
            previous = [r for line in old.splitlines() if (r := bridge(line))]
            if rows:
                chosen = choose(rows, previous, scores, state["salt"], epoch)
                text = replace_bridges(text, chosen)
                print(source.stem, len(chosen), "of", len(rows))
            out = staged / source.name
            out.write_text(text)
            shutil.copystat(source, out)
            changed |= text != old
        if changed:
            verify_all(staged, image)
            target.mkdir(exist_ok=True)
            exchange(staged, target)
            backup = root / "previous-selection"
            if backup.exists():
                exchange(staged, backup)
            else:
                os.rename(staged, backup)
    write_json(path, state)
    return changed


def apply(root, container, health):
    # Try at most one unhealthy, unused slot per run. Core checks again while
    # excluding new streams and competing probes under its own lock.
    now = int(time.time())
    record = root / "rotation.json"
    state = json.loads(record.read_text()) if record.exists() else {}
    if now < state.get("next", 0):
        return
    active = set(health["healthy_ports"] + health["in_use_ports"])
    names = sorted(p.name for p in (root / "multitor/templates/tor").glob("*.cfg"))
    count = int(subprocess.check_output(["docker", "exec", container, "printenv", "TOR_INSTANCES"]))
    slots = [9000 + (state.get("slot", 0) + i) % count for i in range(count)]
    for slot in slots:
        if slot in active:
            continue
        index = state.get("index", 0) % len(names)
        args = ["docker", "exec", container, "python3", "/usr/src/app/lib/reload_idle.py", str(slot)]
        if count < len(names):
            args.append(names[index])
        rc = subprocess.run(args, timeout=45).returncode
        if rc not in (0, 3, 4):
            raise RefreshError("idle reload failed")
        misses = 0 if active else min(3, state.get("misses", 0) + 1)
        write_json(record, dict(index=index+1, slot=slot-8999, misses=misses,
                                next=now+min(DAY, 7200 * 2**misses)))
        return


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    parser.add_argument("image")
    parser.add_argument("--container")
    args = parser.parse_args()
    health = read_health(args.container) if args.container else {}
    select(args.root, args.image, health)
    if health and not (args.root / "stopped").exists():
        apply(args.root, args.container, health)
