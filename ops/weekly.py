"""Upgrade isolated, preconfigured proxy services on local Docker."""
import copy
import fcntl
import hashlib
from functools import lru_cache
import json
import os
from pathlib import Path
import platform
import re
import shutil
import signal
import subprocess
import sys
import time

import weekly_aether as aether

ROOT = Path(__file__).resolve().parents[1]
STACK = ROOT / "stack.json"
STOP = ROOT / "stopped"
PSI = "swarupsengupta2007/psiphon"
DIGEST = re.compile("sha256:[0-9a-f]{64}")
PORTS = {"aether2": [1819], "psiphon2": [2080, 9080], "warp2": [9086], "multitor2": [26378]}


def command(*args, timeout=60):
    return subprocess.run(args, timeout=timeout, check=True, capture_output=True).stdout


def docker(*args, timeout=60):
    return command("docker", *args, timeout=timeout)


def manifest(raw, machine):
    arch = aether.PLATFORMS[machine][0]
    matches = [item["digest"] for item in json.loads(raw)["manifests"]
               if item["platform"]["os"] == "linux" and item["platform"]["architecture"] == arch]
    if len(matches) != 1 or not DIGEST.fullmatch(matches[0]):
        raise ValueError("ambiguous platform")
    return PSI + "@" + matches[0]


def status(name):
    c = json.loads(docker("inspect", "--type", "container", name))[0]
    if STOP.exists() or c["State"]["Status"] != "running" or c["State"]["Paused"]:
        return None
    if c["Config"]["Labels"].get("com.docker.compose.service") != "nr-" + name:
        raise ValueError("unexpected service")
    return c["Id"], c["State"]["StartedAt"], c["Image"]


def dependency_unchanged(name, core):
    return name == "warp2" or status("multitor2") == core


def candidate_failed(name):
    """Distinguish a known restart loop or OOM from a possible operator stop."""
    c = json.loads(docker("inspect", "--type", "container", name))[0]
    state = c["State"]
    return (not STOP.exists() and not state["Paused"]
            and c["Config"]["Labels"].get("com.docker.compose.service") == "nr-" + name
            and (state["Restarting"] or state["OOMKilled"]))


def healthy(name):
    for port in PORTS[name]:
        proto = "http" if port == 9080 else "socks5h"
        try:
            code = command("curl", "--disable", "-fsS", "--max-time", "23", "--max-filesize",
                           "4096", "--noproxy", "", "--proxy", f"{proto}://127.0.0.1:{port}",
                           "-o", os.devnull, "-w", "%{response_code}", "https://example.com/")
            if code != b"200":
                return False
        except subprocess.SubprocessError:
            return False
    return True


@lru_cache(maxsize=1)
def revision():
    ref = command("git", "-c", "credential.helper=", "-c", "http.followRedirects=false",
                  "ls-remote", "--exit-code", f"https://github.com/{aether.PROJECT}.git",
                  "refs/heads/main", timeout=40).decode("ascii").split()
    if len(ref) != 2 or ref[1] != "refs/heads/main" or not re.fullmatch("[0-9a-f]{40}", ref[0]):
        raise ValueError("unexpected revision")
    print("Approved Compose revision", ref[0])
    return ref[0]


def staged_image(name, approved, current, stage):
    """Reuse only an image tested by this installer against this exact base."""
    cache = ROOT / ".runtime"
    cache.mkdir(mode=0o700, exist_ok=True)
    record = cache / (name + ".json")
    # Invalidate the receipt on a platform, base, policy or release change.
    policy = hashlib.sha256()
    for path in sorted((ROOT / "ops").glob("weekly*.py")):
        policy.update(hashlib.sha256(path.read_bytes()).digest())
    key = [name, platform.machine(), current, approved, policy.hexdigest()]
    if record.is_file() and not record.is_symlink() and record.stat().st_size <= 1024:
        try:
            saved = json.loads(record.read_bytes())
            candidate = saved["image"]
            digest = hashlib.sha256(json.dumps(key + [candidate]).encode()).hexdigest()
            if DIGEST.fullmatch(candidate) and saved["digest"] == digest:
                tag = f"local/{name}:" + candidate[7:]
                if aether.inspect(tag, platform.machine()) == candidate:
                    print(name, "reusing verified candidate")
                    return tag
        except (ValueError, KeyError, TypeError):
            pass  # Corrupt receipt or removed image. Restage and recheck all pins.
    new = stage(approved, current)
    if new == current:
        return None
    if not DIGEST.fullmatch(new):
        raise ValueError("invalid candidate image")
    tag = f"local/{name}:" + new[7:]
    docker("tag", new, tag)
    if aether.inspect(tag, platform.machine()) != new:
        raise ValueError("staged tag changed")
    digest = hashlib.sha256(json.dumps(key + [new]).encode()).hexdigest()
    tmp = record.with_suffix(".tmp")
    tmp.write_text(json.dumps({"image": new, "digest": digest}))
    os.replace(tmp, record)
    return tag


def resolve(name, image, current):
    if name != "psiphon2":
        if name == "warp2":
            from weekly_warp import stage
        elif name == "multitor2":
            from weekly_core import stage
        else:
            stage = aether.stage
        return staged_image(name, revision(), current, stage) or image
    raw = docker("buildx", "imagetools", "inspect", "--raw", PSI + ":latest", timeout=100)
    tag = manifest(raw, platform.machine())
    print("Psiphon index", hashlib.sha256(raw).hexdigest(), "platform", tag.split("@")[1])
    if tag != image:
        try:
            metadata = json.loads(docker("image", "inspect", tag))[0]
        except subprocess.CalledProcessError:
            docker("pull", tag, timeout=240)
            metadata = json.loads(docker("image", "inspect", tag))[0]
        if (metadata["Architecture"] != aether.PLATFORMS[platform.machine()][0] or
                metadata["Os"] != "linux" or tag not in metadata["RepoDigests"]):
            raise ValueError("unexpected image")
        docker("run", "--rm", "--network=none", "--read-only", "--cap-drop=ALL",
               "--user=1000:1000", "--pids-limit=64", "--memory=192m",
               "--security-opt=no-new-privileges", "--entrypoint", "/bin/sh", tag,
               "-ec", "test -x /usr/local/bin/psiphon; command -v sha256sum")
    return tag


def install(config):
    tmp = STACK.with_suffix(".new")
    tmp.write_text(json.dumps(config, indent=2))
    docker("compose", "-f", tmp, "config", "-q")
    os.replace(tmp, STACK)


def up(service):
    docker("compose", "-f", STACK, "up", "-d", "--no-deps", "--no-build",
           "--pull", "never", service, timeout=120)


def core_update(prior, proposed, initial, slot):
    # Snapshot before allowing the new launcher to touch any state.
    # An idle host may still have the internal Psiphon and MASQUE streams.
    cfg = copy.deepcopy(prior)
    svc = "nr-multitor2"
    cfg["services"][svc]["image"] = proposed
    old = prior["volumes"]["torstate"]["name"]
    new = "torstate-" + slot.name
    cfg["volumes"]["torstate"] = {"name": new, "external": True}
    docker("volume", "create", new)
    docker("tag", initial[2], "recovery/multitor2:" + initial[2][7:31])
    if status("multitor2") != initial:
        return
    interrupted = False
    try:
        docker("stop", "-t", "30", initial[0])
        docker("run", "--rm", "--network=none", "--entrypoint", "sh",
               "-v", old + ":/old:ro", "-v", new + ":/new", initial[2], "-ec",
               'test -z "$(ls -A /new)"; cp -a /old/. /new/; chmod 700 /new', timeout=150)
        install(cfg)
        if STOP.exists():
            raise ValueError("stop requested")
        up(svc)
        for _ in range(24):
            time.sleep(15)
            if STOP.exists() or not status("multitor2"):
                interrupted = STOP.exists() or not candidate_failed("multitor2")
                raise ValueError("core not running")
            if healthy("multitor2"):
                print("Verified new core", proposed)
                return
        raise ValueError("no healthy SOCKS route")
    except BaseException:
        install(prior)
        if not interrupted and not STOP.exists():
            up(svc)
        raise


def rollout(name, prior, proposed, initial, core):
    service = "nr-" + name
    if not healthy(name) or not dependency_unchanged(name, core) or status(name) != initial:
        raise ValueError("service changed or not healthy")
    if name == "multitor2":
        for port in (26378, 2080, 9080, 1819):
            if command("ss", "-Hnt", "state", "established", "sport", "=", f":{port}").strip():
                raise ValueError("active proxy sessions")
    # Stage into a fresh state directory. No candidate can write to the previous DB.
    slot = ROOT / "revisions" / (name + "-" + str(time.time_ns()))
    slot.mkdir(parents=True, mode=0o700)
    before = slot / "previous.json"
    before.write_text(json.dumps(prior, indent=2))
    if name == "multitor2":
        return core_update(prior, proposed, initial, slot)
    cfg = copy.deepcopy(prior)
    svc = cfg["services"][service]
    svc["image"] = proposed
    data = slot / "state"
    data.mkdir(mode=0o700)
    mount = next(v for v in svc["volumes"] if v["target"] == "/config")
    old = Path(mount["source"])
    mount["source"] = str(data)
    if name == "psiphon2":
        settings = json.loads((old / "psiphon.config").read_bytes())
        if settings["UpstreamProxyUrl"] != "socks5://multitor2:16378":
            raise ValueError("upstream changed")
        next(v for v in cfg["services"]["nr-psiphon-seeder"]["volumes"]
             if v["target"] == "/config")["source"] = str(data)
    docker("tag", initial[2], "recovery/" + name + ":" + initial[2][7:31])
    if status(name) != initial or not dependency_unchanged(name, core):
        return
    interrupted = False
    try:
        docker("stop", "-t", "25", initial[0])
        # Docker cp reads even a stopped, root-owned client identity. Extract
        # without privileged ownership and reject links, devices and traversal.
        import io
        import tarfile
        raw = docker("cp", initial[0] + ":/config/.", "-", timeout=100)
        with tarfile.open(fileobj=io.BytesIO(raw)) as archive:
            for entry in archive:
                if not (entry.isfile() or entry.isdir()):
                    raise ValueError("unexpected state member")
                relative = Path(entry.name)
                if relative.is_absolute() or ".." in relative.parts:
                    raise ValueError("unsafe client path")
                dest = data / relative
                if entry.isdir():
                    dest.mkdir(exist_ok=True, parents=True)
                else:
                    dest.parent.mkdir(exist_ok=True, parents=True)
                    with dest.open("xb") as target:
                        shutil.copyfileobj(archive.extractfile(entry), target)
        if name == "aether2" and not list(data.glob("*.toml")):
            raise ValueError("missing identity")
        if name == "warp2" and not (data / "primary/wgcf-identity.json").is_file():
            raise ValueError("missing identity")
        if name == "psiphon2":
            db = data / "ca.psiphon.PsiphonTunnel.tunnel-core/datastore/psiphon.boltdb"
            command(ROOT / "bin/bbolt", "check", db, timeout=90)
            if (data / "psiphon.config").read_bytes() != (old / "psiphon.config").read_bytes():
                raise ValueError("config mismatch")
        if STOP.exists() or not dependency_unchanged(name, core):
            raise ValueError("intent changed")
        install(cfg)
        if STOP.exists() or not dependency_unchanged(name, core):
            raise ValueError("stop during installation")
        up(service)
        for _ in range(10):
            time.sleep(15)
            if STOP.exists() or not status(name):
                interrupted = STOP.exists() or not candidate_failed(name)
                raise ValueError("client not running")
            if healthy(name):
                print(name, "verified", proposed)
                return
        raise ValueError("health check failed")
    except BaseException:
        install(prior)
        if not interrupted and not STOP.exists() and dependency_unchanged(name, core):
            up(service)
            print(name, "restored previous version")
        raise


def update(name):
    core = None if name == "warp2" else status("multitor2")
    if not core and name != "warp2":
        return
    original = status(name)
    if not original:
        return
    cfg = json.loads(STACK.read_bytes())
    image = cfg["services"]["nr-" + name]["image"]
    if json.loads(docker("image", "inspect", image))[0]["Id"] != original[2]:
        raise ValueError("installed image differs from approved manifest")
    proposed = resolve(name, image, original[2])
    if proposed == image:
        print(name, "unchanged")
        return
    if shutil.disk_usage(ROOT).free < 1 << 30:
        raise ValueError("low space")
    rollout(name, cfg, proposed, original, core)


def main():
    os.umask(0o077)
    os.environ["GIT_TERMINAL_PROMPT"] = "0"
    os.environ.pop("DOCKER_CONTEXT", None)
    os.environ["DOCKER_HOST"] = "unix:///var/run/docker.sock"
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(1))
    failed = False
    with (ROOT / "maintenance.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        for name in PORTS:
            try:
                update(name)
            except Exception as exc:
                print(name, "update failed:", type(exc).__name__, file=sys.stderr)
                failed = True
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
