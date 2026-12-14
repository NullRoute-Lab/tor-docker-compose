"""Refresh public bridges without replacing local routing or resurrecting removed entries."""
import argparse
import contextlib
import ctypes
import fcntl
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.parse
from datetime import datetime, timezone, timedelta

ROOT = Path(__file__).resolve().parents[1]
TEMPLATES = Path("multitor/templates/tor")
KINDS = ("webtunnel", "obfs4", "obfs4-ipv6", "vanilla")
API = "https://api.github.com/repos/NullRoute-Lab/Tor-Bridges-Collector"
RAW = "https://raw.githubusercontent.com/NullRoute-Lab/Tor-Bridges-Collector"
FLOOR = "0be184243a0ca73faa8a7d4f72064e2027e4560a"
LEGACY = "a85c3bafda34eb0c148b45a3d74f5baab5750112"
LIMIT = 4 * 1024 * 1024
PRIVATE = ".collector-private.json"
PREVIOUS = ".collector-previous"
PENDING = ".collector-transaction"
BASELINE = ".collector-baseline"
MARKER = ".collector-revision"
# This public vanilla row contains two addresses before the fingerprint.
# Tor rejects it. Quarantine only these exact bytes until the publisher fixes it.
INVALID_VANILLA = "ebda787aa411abf428e94b628c95bd017932fb71919ccfcb94ad70eb45a5843e"


class RefreshError(Exception):
    pass


def run(args, data=None, env=None):
    try:
        result = subprocess.run(args, input=data, env=env, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, timeout=95)
    except subprocess.TimeoutExpired:
        raise RefreshError(f"{Path(args[0]).name} timed out") from None
    if result.returncode:
        # curl options, Tor diagnostics and Git output may contain private data.
        raise RefreshError(f"{Path(args[0]).name} failed (exit {result.returncode})")
    return result.stdout


def download(url):
    args = ["curl", "--disable", "--fail", "--silent", "--proto", "=https",
            "--max-filesize", str(LIMIT), "--connect-timeout", "10", "--max-time", "35",
            "--retry-max-time", "60", "--retry", "1"]
    if os.environ.get("SOCKS5_PROXY"):
        args.extend(["--proxy", os.environ["SOCKS5_PROXY"]])
    data = run([*args, "--", url])
    if not 0 < len(data) <= LIMIT:
        raise RefreshError("empty or oversized response")
    return data


def commit_id(value):
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{40}", value):
        raise RefreshError("invalid Collector revision")
    return value


def template(kind):
    return f"torrc-template-{kind}.cfg"


def bridge(line):
    fields = line.strip().split(None, 1)
    if len(fields) != 2 or fields[0].lower() != "bridge":
        return None
    return " ".join(re.split(r"\s+#", fields[1], maxsplit=1)[0].split())


def quarantined(kind, value):
    return kind == "vanilla" and hashlib.sha256(value.encode()).hexdigest() == INVALID_VANILLA


FINGERPRINT = re.compile(r"[0-9a-fA-F]{40}")


def require(condition, reason):
    if not condition:
        raise RefreshError(reason)


def public(addr):
    return addr.is_global and not (addr.is_multicast or addr.is_reserved or
                                   addr.is_unspecified or addr.is_loopback or
                                   addr.is_link_local or getattr(addr, "ipv4_mapped", None))


def valid_host(host):
    try:
        return public(ipaddress.ip_address(host))
    except ValueError:
        pass
    labels = host.rstrip(".").lower().split(".")
    return (len(host) <= 253 and len(labels) >= 2 and
            labels[-1] not in {"local", "localhost", "internal", "onion", "home", "lan"} and
            re.fullmatch("[a-z]{2,63}", labels[-1]) and
            all(re.fullmatch("[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", x) for x in labels))


def check_record(name, line):
    """Return only aggregate-safe reasons. No address, URL or fingerprint in errors."""
    arg = line.split(" ")
    web = name == "bridges-webtunnel"
    vanilla = name == "bridges-vanilla"
    if not vanilla:
        require(arg.pop(0) == ("webtunnel" if web else "obfs4"), "unexpected transport")
    if len(arg) < 2 or not FINGERPRINT.fullmatch(arg[1]):
        return "fields"
    endpoint = re.fullmatch(r"(\[[a-fA-F0-9:]+\]|[0-9.]+):([0-9]{1,5})", arg[0])
    if not endpoint or not 1 <= int(endpoint[2]) <= 65535:
        return "endpoint"
    try:
        addr = ipaddress.ip_address(endpoint[1].strip("[]"))
    except ValueError:
        return "endpoint"
    if web:
        # WebTunnel uses a documentation address as a placeholder. The URL
        # determines the connection. Do not accept this range for actual relays.
        if not public(addr) and addr not in ipaddress.ip_network("2001:db8::/32"):
            return "non-public"
    elif not public(addr):
        return "non-public"
    elif addr.version != (6 if name == "bridges-obfs4-ipv6" else 4):
        return "family"
    if vanilla:
        return None if len(arg) == 2 else "fields"
    if not web:
        # obfs4proxy expects a 20-byte identity followed by a 32-byte key.
        if (len(arg) != 4 or
                not re.fullmatch(r"cert=[a-zA-Z0-9+/]{70}", arg[2]) or
                not arg[2].endswith(("A", "Q", "g", "w"))):
            return "certificate"
        if not re.fullmatch("iat-mode=[012]", arg[3]):
            return "iat-mode"
        return None

    if len(arg) not in (4, 5) or not re.fullmatch(r"ver=\d{1,3}\.\d{1,3}\.\d{1,3}", arg[-1]):
        return "version"
    if len(arg) == 5:
        option, _, value = arg[2].partition("=")
        if option == "servername":
            if not valid_host(value):
                return "servername"
        elif option == "sni-imitation":
            if not all(valid_host(host) for host in value.split(",")):
                return "sni-imitation"
        else:
            return "option"
    if not re.fullmatch(r"url=https://[a-zA-Z0-9.:-]+(?:/[a-zA-Z0-9/._~%+-]*)?", arg[-2]):
        return "url"
    try:
        u = urllib.parse.urlsplit(arg[-2][4:])
        if not valid_host(u.hostname or "") or u.port == 0 or u.netloc.endswith(":"):
            return "url"
    except ValueError:
        return "url"
    return None


def public_rows(kind, data):
    # The publisher quarantines isolated bad rows. Refuse a manifest if
    # even one unvalidated row slipped into the published list.
    require(0 < len(data) <= LIMIT and re.fullmatch(rb"[ -~\n]+", data),
            "invalid public list encoding")
    rows = data.decode("ascii").splitlines()
    require(rows and len(rows) == len(set(rows)), "empty or duplicate public rows")
    for row in rows:
        require(0 < len(row) <= 2048, "invalid public row size")
        require(check_record("bridges-" + kind, row) is None, f"invalid public {kind} record")
    return rows


class Collector:
    def __init__(self, directory, cache=None):
        self.directory = directory
        self.cache = cache
        self.metadata = None
        self.downloads = 0
        self.retain = set()
        if directory:
            self.rev = commit_id(self.git("rev-parse", "HEAD").decode().strip())
        elif cache:
            self.check_publication(cache)
        else:
            obj = json.loads(download(f"{API}/git/ref/heads/main"))["object"]
            self.rev = commit_id(obj["sha"])
            # The upstream can remain unchanged for months. Check the last
            # successful feed job instead of requiring recent commits.
            path = "actions/workflows/feed.yml/runs?branch=main&status=success&per_page=1"
            runs = json.loads(download(f"{API}/{path}"))["workflow_runs"]
            require(runs and runs[0]["conclusion"] == "success", "no recent feed check")
            checked = datetime.fromisoformat(runs[0]["updated_at"].replace("Z", "+00:00"))
            age = datetime.now(timezone.utc) - checked
            require(timedelta(minutes=-10) <= age <= timedelta(days=10), "stale feed check")
            self.require_ancestor(commit_id(runs[0]["head_sha"]))

    def check_publication(self, cache):
        # Fetch commit and tree metadata only. Git proves ancestry and blob
        # identity without the anonymous REST quota or a deployed credential.
        repo = cache / "refs.git"
        require(not repo.is_symlink(), "invalid metadata directory")
        if not repo.exists():
            run(["git", "init", "--bare", "--quiet", repo])
        self.metadata = repo
        remote = "https://github.com/NullRoute-Lab/Tor-Bridges-Collector.git"
        env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_ALLOW_PROTOCOL": "https"}
        run(["git", "-C", repo, "-c", "credential.helper=", "-c", "http.followRedirects=false",
             "-c", "core.hooksPath=/dev/null", "fetch", "--quiet", "--atomic", "--no-tags",
             "--filter=blob:none", "--no-recurse-submodules", remote,
             "refs/heads/main:refs/heads/main", "refs/heads/feed-status:refs/heads/feed-status"], env=env)
        self.rev = commit_id(self.git("rev-parse", "refs/heads/main").decode().strip())
        status = commit_id(self.git("rev-parse", "refs/heads/feed-status").decode().strip())
        raw = download(f"{RAW}/{status}/status.json")
        require(len(raw) < 2048, "oversize status")
        receipt = json.loads(raw)
        require(receipt["revision"] == self.rev, "published revision not yet checked")
        checked = datetime.fromisoformat(receipt["checked_at"].replace("Z", "+00:00"))
        age = datetime.now(timezone.utc) - checked
        require(timedelta(minutes=-10) <= age <= timedelta(days=10), "stale weekly check")
        self.feed_digest = receipt["feed_sha256"]

    def git(self, *args):
        # Offline mode must not trigger lazy fetches in partial clones.
        return run(["git", "--no-replace-objects", "-C", self.directory or self.metadata, *args],
                   env={**os.environ, "GIT_NO_LAZY_FETCH": "1", "GIT_ALLOW_PROTOCOL": ""})

    def require_ancestor(self, previous):
        if previous == self.rev:
            return
        if self.directory or self.metadata:
            self.git("merge-base", "--is-ancestor", previous, self.rev)
        else:
            comparison = json.loads(download(f"{API}/compare/{previous}...{self.rev}?per_page=1"))
            require(comparison["status"] == "ahead" and comparison["behind_by"] == 0,
                    "stale or divergent Collector revision")

    def lists(self, rev):
        rev = commit_id(rev)
        if self.metadata:
            blobs = {}
            paths = ["feed.json", *("bridges-" + k for k in KINDS)]
            for row in self.git("ls-tree", rev, "--", *paths).decode().splitlines():
                info, name = row.split("\t", 1)
                mode, kind, sha = info.split()
                if (mode, kind) == ("100644", "blob"):
                    blobs[name] = (sha, None)
        elif self.directory:
            blobs = {}
            paths = ["feed.json", *("bridges-" + k for k in KINDS)]
            for row in self.git("ls-tree", "-l", rev, "--", *paths).decode().splitlines():
                info, name = row.split("\t", 1)
                mode, kind, sha, size = info.split()
                if (mode, kind) == ("100644", "blob"):
                    blobs[name] = (sha, int(size))
        else:
            tree = json.loads(download(f"{API}/git/trees/{rev}"))
            require(not tree["truncated"], "incomplete Collector tree")
            blobs = {x["path"]: (x["sha"], x["size"]) for x in tree["tree"]
                     if x["type"] == "blob" and x["mode"] == "100644"}

        def read(name):
            require(name in blobs and (blobs[name][1] is None or 0 < blobs[name][1] <= LIMIT), "missing or unsafe Collector file")
            def matches(value):
                header = f"blob {len(value)}\0".encode()
                sha = hashlib.sha1(header + value, usedforsecurity=False).hexdigest()
                return sha == blobs[name][0] and blobs[name][1] in (None, len(value)) and 0 < len(value) <= LIMIT

            # Git tree mode and size are checked even for an existing object.
            # Unrelated changes and weekly checks leave cached datasets untouched.
            obj = commit_id(blobs[name][0])
            self.retain.add(obj)
            if self.cache:
                path = self.cache / obj
                if (not path.is_symlink() and path.is_file() and path.stat().st_size <= LIMIT):
                    data = path.read_bytes()
                    if matches(data):
                        return data
            if self.directory:
                data = self.git("show", f"{rev}:{name}")
            else:
                data = download(f"{RAW}/{rev}/{name}")
                self.downloads += int(name.startswith("bridges-"))
            require(matches(data), "Collector blob mismatch")
            if self.cache:
                with tempfile.NamedTemporaryFile(dir=self.cache, delete=False) as tmp:
                    tmp.write(data)
                    tmp.flush()
                    os.fsync(tmp.fileno())
                os.replace(tmp.name, path)
            return data

        if rev == LEGACY:
            # Historic pre-manifest rows are only a subtraction baseline.
            # The first-party floor prevents promoting this as a candidate.
            return {k: read("bridges-" + k).decode("ascii").splitlines() for k in KINDS}
        feed = read("feed.json")
        if self.metadata and rev == self.rev:
            require(hashlib.sha256(feed).hexdigest() == self.feed_digest, "unchecked feed manifest")
        manifest = json.loads(feed)
        require(manifest["schema"] == 1, "unsupported feed format")
        commit_id(manifest["upstream_sha"])
        lists = {}
        for kind in KINDS:
            name = "bridges-" + kind
            meta = manifest["files"][name]
            data = read(name)
            require(hashlib.sha256(data).hexdigest() == meta["sha256"], "manifest hash mismatch")
            lists[kind] = public_rows(kind, data)
            require(len(lists[kind]) == meta["count"], "manifest count mismatch")
        return lists


def replace_bridges(text, desired):
    """Keep non-bridge directives and comments, including annotations on retained entries."""
    wanted = set(desired)
    lines = text.splitlines(keepends=True)
    existing = {bridge(line) for line in lines}
    missing = [f"Bridge {row}\n" for row in desired if row not in existing]
    result = []
    for line in lines:
        row = bridge(line)
        if row is not None and missing:
            result.extend(missing)
            missing.clear()
        if row is None or row in wanted:
            result.append(line)
            wanted.discard(row)
    if missing:
        result.extend(["\n", *missing])
    return "".join(result)


def verify(path, image):
    if image or not shutil.which("tor"):
        if not image:
            image = run(["docker", "inspect", "--type", "container", "-f", "{{.Image}}", "multitor2"]).decode().strip()
        args = ["docker", "run", "--rm", "--pull=never", "--network=none", "-i", "--entrypoint", "tor", image]
    else:
        args = ["tor"]
    try:
        with tempfile.TemporaryDirectory() as data:
            run([*args, "--verify-config", "-f", "-", "--DataDirectory", data], path.read_bytes())
    except RefreshError:
        raise RefreshError(f"Tor rejected {path.name} or the validator was unavailable") from None


@contextlib.contextmanager
def locked(directory):
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def exchange(left, right):
    # Both directories are on the same Linux filesystem. An interrupted install
    # exposes either the entire old batch or the entire new batch.
    swap = getattr(ctypes.CDLL(None, use_errno=True), "renameat2", None)
    if swap is None or swap(-100, os.fsencode(left), -100, os.fsencode(right), 2) != 0:
        raise RefreshError("atomic directory exchange unavailable on the template filesystem")


def sync(path):
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def identity(directory):
    info = directory.stat()
    return [info.st_dev, info.st_ino]


def clean_tree(directory):
    require(directory.is_dir() and not directory.is_symlink(), "invalid template directory")
    for path in directory.iterdir():
        require(not path.is_symlink() and path.is_file(), "unexpected template entry")
    require(all((directory / template(k)).exists() for k in KINDS), "missing template")


def copy_templates(source, destination):
    shutil.copytree(source, destination)
    for original in (source, *source.iterdir()):
        path = destination / original.relative_to(source)
        a, b = original.stat(), path.stat()
        if (a.st_uid, a.st_gid) != (b.st_uid, b.st_gid):
            os.chown(path, a.st_uid, a.st_gid, follow_symlinks=False)
            shutil.copystat(original, path, follow_symlinks=False)


def finish(target):
    """Replay a committed exchange or discard an interrupted preparation."""
    parent = target.parent
    pending = parent / PENDING
    previous = parent / PREVIOUS
    if not pending.exists():
        return
    record = json.loads((pending / "transaction.json").read_text())
    require(record["name"] == target.name, "unrelated transaction in progress")
    current = identity(target)
    if current == record["before"]:
        shutil.rmtree(pending)
        sync(parent)
        return
    require(current == record["after"] and identity(pending / "tor") == record["before"],
            "template directory changed during recovery")
    # These external files may be partly installed after a crash. The
    # journal persists until both have been durably replayed.
    for name in (PRIVATE, MARKER):
        new = pending / "new" / name
        if new.is_file():
            tmp = pending / "metadata.tmp"
            tmp.write_bytes(new.read_bytes())
            tmp.chmod(0o600)
            sync(tmp)
            os.replace(tmp, parent / name)
        else:
            (parent / name).unlink(missing_ok=True)
    sync(parent)
    if previous.exists():
        shutil.rmtree(previous)
    os.rename(pending, previous)
    sync(parent)


def activate(target, staging):
    parent = target.parent
    pending = parent / PENDING
    old = staging / "old"
    old.mkdir()
    for name in (MARKER, PRIVATE):
        if (parent / name).is_file():
            shutil.copyfile(parent / name, old / name)
    journal = {"name": target.name, "before": identity(target), "after": identity(staging / "tor")}
    (staging / "transaction.json").write_text(json.dumps(journal))
    for path in staging.rglob("*"):
        if path.is_file():
            sync(path)
    for name in ("tor", "new", "old", "."):
        sync(staging / name)
    os.rename(staging, pending)
    sync(parent)
    exchange(pending / "tor", target)
    sync(pending)
    sync(parent)
    finish(target)


def migration(parent, kind):
    directory = parent / BASELINE
    if directory.exists():
        path = directory / ("bridges-" + kind)
        require(path.is_file() and not path.is_symlink(), "invalid migration baseline")
        return {line.strip() for line in path.read_text().splitlines() if line.strip()}
    data = run(["git", "-C", ROOT, "show", f"HEAD:{TEMPLATES / template(kind)}"]).decode()
    return {row for line in data.splitlines() if (row := bridge(line)) is not None}


def refresh(args):
    require(not args.template_dir.is_symlink(), "template directory cannot be a symlink")
    target = args.template_dir.resolve()
    parent = target.parent
    with locked(parent):
        for name in (PENDING, PREVIOUS, PRIVATE, MARKER, BASELINE):
            require(not (parent / name).is_symlink(), "unexpected metadata symlink")
        if (parent / PREVIOUS).exists() and not (parent / PENDING).exists():
            history = json.loads((parent / PREVIOUS / "transaction.json").read_text())
            require(history["name"] == target.name, "unrelated previous generation")
        finish(target)
        clean_tree(target)
        if getattr(args, "rollback", False):
            previous = parent / PREVIOUS
            clean_tree(previous / "tor")
            with tempfile.TemporaryDirectory(prefix=".collector-stage-", dir=parent) as tmp:
                staging = Path(tmp)
                copy_templates(previous / "tor", staging / "tor")
                shutil.copytree(previous / "old", staging / "new")
                activate(target, staging)
            print("Restored previous bridge generation")
            return True

        cache = parent / ".collector-objects"
        require(not cache.is_symlink(), "invalid cache path")
        cache.mkdir(mode=0o700, exist_ok=True)
        source = Collector(args.collector_dir, cache)
        source.require_ancestor(FLOOR)
        marker = parent / MARKER
        if not marker.exists():
            marker = target / MARKER  # legacy marker, removed on next exchange
        previous = commit_id(marker.read_text().strip()) if marker.exists() else None
        if previous:
            source.require_ancestor(previous)
        incoming = source.lists(source.rev)
        if previous:
            baseline = incoming if previous == source.rev else source.lists(previous)
        else:
            baseline = {kind: migration(parent, kind) for kind in KINDS}
        # Keep the new and previous public objects. A failed transfer never
        # removes an object. Leave unrelated files and the metadata repo alone.
        retain = getattr(source, "retain", None)
        if isinstance(retain, set) and len(retain) >= len(KINDS) + 1 and previous != source.rev:
            for entry in cache.iterdir():
                if re.fullmatch(r"[a-f0-9]{40}", entry.name) and entry.name not in retain:
                    entry.unlink()
        print("Downloaded bridge lists:", getattr(source, "downloads", 0))
        layer = parent / PRIVATE
        private = json.loads(layer.read_text()) if layer.exists() else {}
        overlay = {}
        rendered = {}
        for kind in KINDS:
            text = (target / template(kind)).read_text()
            local = {row for line in text.splitlines() if (row := bridge(line)) is not None
                     and not quarantined(kind, row)}
            old, new = set(baseline[kind]), set(incoming[kind])
            removed = old - new
            if len(removed) * 20 > len(old) and args.accept_removals != source.rev:
                raise RefreshError(f"{kind} lost {len(removed)} of {len(old)} public entries at "
                                   f"{source.rev}, review this revision")
            # An operator addition may appear in a later public feed. Preserve
            # its local ownership until the operator removes it themselves.
            additions = (local - old) | (local & set(private.get(kind, [])))
            overlay[kind] = sorted(additions)
            suppressed = old - local
            desired = [row for row in incoming[kind] if row not in suppressed]
            desired.extend(sorted(additions - new))
            require(desired, f"no active bridges would remain in {kind}")
            output = replace_bridges(text, desired)
            if text != output:
                rendered[kind] = output
            print(f"{kind}: {len(desired)} active, {len(removed)} public removals, "
                  f"{len(additions - new)} local-only", flush=True)
        if not rendered and previous == source.rev and private == overlay and not (target / MARKER).exists():
            print("Unchanged bridge generation")
            return False

        with tempfile.TemporaryDirectory(prefix=".collector-stage-", dir=parent) as tmp:
            staging = Path(tmp)
            staged = staging / "tor"
            copy_templates(target, staged)
            (staged / MARKER).unlink(missing_ok=True)
            for kind, text in rendered.items():
                (staged / template(kind)).write_text(text)
            new = staging / "new"
            new.mkdir()
            (new / MARKER).write_text(source.rev + "\n")
            (new / PRIVATE).write_text(json.dumps(overlay, sort_keys=True) + "\n")
            for path in sorted(staged.glob("*.cfg")):
                verify(path, args.tor_image)
            activate(target, staging)
        print(f"Installed Collector {source.rev}")
        return bool(rendered)


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--collector-dir", type=Path, help="use the committed HEAD of a reviewed local Collector checkout")
    parser.add_argument("--template-dir", type=Path, default=ROOT / TEMPLATES)
    parser.add_argument("--tor-image", help="validate offline with this installed Docker image")
    parser.add_argument("--accept-removals", metavar="FULL_COMMIT", help="approve reviewed losses above 5%% at this revision")
    parser.add_argument("--rollback", action="store_true", help="restore previous templates and private metadata offline")
    try:
        refresh(parser.parse_args())
    except (RefreshError, OSError, ValueError, KeyError, TypeError, AttributeError) as error:
        # Unicode errors and malformed API responses can include untrusted data.
        print(str(error) if isinstance(error, RefreshError) else f"Refresh failed ({type(error).__name__})", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
