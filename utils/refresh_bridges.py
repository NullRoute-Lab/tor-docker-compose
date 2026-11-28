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

ROOT = Path(__file__).resolve().parents[1]
TEMPLATES = Path("multitor/templates/tor")
KINDS = ("webtunnel", "obfs4", "obfs4-ipv6", "vanilla")
API = "https://api.github.com/repos/NullRoute-Lab/Tor-Bridges-Collector"
RAW = "https://raw.githubusercontent.com/NullRoute-Lab/Tor-Bridges-Collector"
FLOOR = "a85c3bafda34eb0c148b45a3d74f5baab5750112"
MARKER = ".collector-revision"
# This public vanilla row contains two addresses before the fingerprint.
# Tor rejects it. Quarantine only these exact bytes until the publisher fixes it.
INVALID_VANILLA = "ebda787aa411abf428e94b628c95bd017932fb71919ccfcb94ad70eb45a5843e"


class RefreshError(Exception):
    pass


def run(args, data=None, env=None):
    result = subprocess.run(args, input=data, env=env, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    if result.returncode:
        # curl options, Tor diagnostics and Git output may contain private data.
        raise RefreshError(f"{Path(args[0]).name} failed (exit {result.returncode})")
    return result.stdout


def download(url):
    args = ["curl", "--fail", "--silent", "--show-error", "--location", "--proto", "=https",
            "--proto-redir", "=https", "--connect-timeout", "15", "--max-time", "120", "--retry", "2"]
    if os.environ.get("SOCKS5_PROXY"):
        args.extend(["--proxy", os.environ["SOCKS5_PROXY"]])
    return run([*args, "--", url])


def commit_id(value):
    if not re.fullmatch(r"[0-9a-f]{40}", value):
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


def public_rows(kind, data):
    result = []
    for line in data.decode().splitlines():
        row = " ".join(line.split())
        if not row or quarantined(kind, row):
            continue
        fields = row.split()
        transport = "obfs4" if kind.startswith("obfs4") else kind
        if kind != "vanilla" and fields.pop(0) != transport:
            raise RefreshError(f"unexpected transport in {kind}")
        if len(fields) < 2 or not re.fullmatch(r"[0-9a-fA-F]{40}", fields[1]):
            raise RefreshError(f"invalid bridge identity in {kind}")
        try:
            host, port = fields[0].rsplit(":", 1)
            address = ipaddress.ip_address(host.strip("[]"))
            valid_port = port.isascii() and port.isdecimal() and 0 < int(port) <= 65535
            if not valid_port or (kind == "obfs4-ipv6" and address.version != 6):
                raise ValueError()
        except ValueError:
            raise RefreshError(f"invalid bridge address in {kind}") from None
        if any("=" not in item for item in fields[2:]):
            raise RefreshError(f"invalid bridge parameter in {kind}")
        result.append(row)
    if not result or len(result) != len(set(result)):
        raise RefreshError(f"empty or duplicated bridge list in {kind}")
    return result


class Collector:
    def __init__(self, directory):
        self.directory = directory
        if directory:
            self.rev = commit_id(self.git("rev-parse", "HEAD").decode().strip())
            ref = subprocess.run(["git", "-C", directory, "rev-parse", "--verify", "--quiet",
                                  "refs/remotes/upstream/main"], capture_output=True)
            if ref.returncode == 0:
                self.require_ancestor(commit_id(ref.stdout.decode().strip()))
        else:
            obj = json.loads(download(f"{API}/git/ref/heads/main"))["object"]
            self.rev = commit_id(obj["sha"])
            comparison = json.loads(download(f"{API}/compare/{self.rev}...scriptzteam:main?per_page=1"))
            if comparison["ahead_by"] != 0:
                raise RefreshError("first-party Collector is behind its upstream")

    def git(self, *args):
        return run(["git", "-C", self.directory, *args], env={**os.environ, "GIT_NO_LAZY_FETCH": "1"})

    def require_ancestor(self, previous):
        if previous == self.rev:
            return
        if self.directory:
            result = subprocess.run(["git", "-C", self.directory, "merge-base", "--is-ancestor",
                                     previous, self.rev], capture_output=True)
            acceptable = result.returncode == 0
        else:
            comparison = json.loads(download(f"{API}/compare/{previous}...{self.rev}?per_page=1"))
            acceptable = comparison["behind_by"] == 0
        if not acceptable:
            raise RefreshError("stale or divergent Collector revision")

    def lists(self, rev):
        if not self.directory:
            tree = json.loads(download(f"{API}/git/trees/{rev}"))
            if tree.get("truncated"):
                raise RefreshError("incomplete Collector tree")
            blobs = {entry["path"]: entry["sha"] for entry in tree["tree"] if entry["type"] == "blob"}
        lists = {}
        for kind in KINDS:
            name = "bridges-" + kind
            if self.directory:
                data = self.git("show", f"{rev}:{name}")
            else:
                data = download(f"{RAW}/{rev}/{name}")
                header = f"blob {len(data)}\0".encode()
                if hashlib.sha1(header + data).hexdigest() != blobs[name]:
                    raise RefreshError(f"download differs from the published blob for {kind}")
            lists[kind] = public_rows(kind, data)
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
    # exposes either the entire old batch or the entire new batch, including its revision.
    swap = getattr(ctypes.CDLL(None, use_errno=True), "renameat2", None)
    if swap is None or swap(-100, os.fsencode(left), -100, os.fsencode(right), 2) != 0:
        raise RefreshError("atomic directory exchange unavailable on the template filesystem")


def refresh(args):
    target = args.template_dir.resolve()
    source = Collector(args.collector_dir)
    source.require_ancestor(FLOOR)
    with locked(target.parent), tempfile.TemporaryDirectory(prefix=".bridge-refresh-", dir=target.parent) as tmp:
        marker = target / MARKER
        previous = commit_id(marker.read_text().strip()) if marker.exists() else None
        if previous:
            source.require_ancestor(previous)
        incoming = source.lists(source.rev)
        if previous:
            baseline = incoming if previous == source.rev else source.lists(previous)
        else:
            baseline = {}
            for kind in KINDS:
                stock = run(["git", "-C", ROOT, "show", f"HEAD:{TEMPLATES / template(kind)}"]).decode()
                baseline[kind] = {row for line in stock.splitlines() if (row := bridge(line)) is not None}
        staged = Path(tmp) / "tor"
        shutil.copytree(target, staged, symlinks=True)
        for kind in KINDS:
            path = staged / template(kind)
            if path.is_symlink() or not path.is_file():
                raise RefreshError(f"expected a regular template for {kind}")
            text = path.read_text()
            local = {row for line in text.splitlines() if (row := bridge(line)) is not None and not quarantined(kind, row)}
            old, new = set(baseline[kind]), set(incoming[kind])
            removed = old - new
            if len(removed) * 10 > len(old) and args.accept_removals != source.rev:
                raise RefreshError(f"{kind} lost {len(removed)} of {len(old)} public entries at {source.rev}; review this revision")
            additions, suppressed = local - old, old - local
            desired = [row for row in incoming[kind] if row not in suppressed]
            desired.extend(sorted(additions - new))
            if not desired:
                raise RefreshError(f"no active bridges would remain in {kind}")
            path.write_text(replace_bridges(text, desired))
            verify(path, args.tor_image)
            print(f"{kind}: {len(desired)} active, {len(removed)} public removals, {len(additions-new)} local-only", flush=True)
        if (staged / MARKER).is_symlink():
            raise RefreshError("invalid revision marker")
        (staged / MARKER).write_text(source.rev + "\n")
        exchange(staged, target)
    print(f"Installed Collector {source.rev}")


def install_scan(args):
    directory = args.scan_result
    target = args.template_dir.resolve()
    path = target / template("relay-scanner")
    rows = [row for line in (directory / "scan.cfg").read_text().splitlines()
            if (row := bridge(line)) is not None]
    cache = directory / "relays"
    if not rows or not cache.stat().st_size:
        raise RefreshError("empty scan result")
    with locked(target.parent), tempfile.TemporaryDirectory(prefix=".bridge-refresh-", dir=target.parent) as tmp:
        staged = Path(tmp) / path.name
        shutil.copy2(path, staged)
        staged.write_text(replace_bridges(path.read_text(), rows))
        verify(staged, args.tor_image)
        os.replace(cache, directory.parent / "relays")
        os.replace(staged, path)
    print(f"Installed {len(rows)} scanned bridges")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--collector-dir", type=Path, help="use the committed HEAD of a reviewed local Collector checkout")
    parser.add_argument("--template-dir", type=Path, default=ROOT / TEMPLATES)
    parser.add_argument("--tor-image", help="validate offline with this installed Docker image")
    parser.add_argument("--accept-removals", metavar="FULL_COMMIT", help="approve a reviewed loss above 10%% for this revision")
    parser.add_argument("--scan-result", type=Path, help=argparse.SUPPRESS)
    try:
        args = parser.parse_args()
        if args.scan_result:
            install_scan(args)
        else:
            refresh(args)
    except (RefreshError, OSError, ValueError, KeyError, TypeError) as error:
        # Unicode errors and malformed API responses can include untrusted data.
        print(str(error) if isinstance(error, RefreshError) else f"Refresh failed ({type(error).__name__})", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
