"""Stage one verified native Aether update. The caller owns rollout and rollback."""
import hashlib
import io
import os
from pathlib import Path
import platform
import re
import subprocess
import tarfile
import tempfile

PROJECT = "NullRoute-Lab/tor-docker-compose"
BASE = "local/proxy-clients:20261214"
PLATFORMS = {"x86_64": ("amd64", 62), "aarch64": ("arm64", 183)}
LIMIT = 32 << 20


def require(condition, reason):
    if not condition:
        raise ValueError(f"Aether staging stopped: {reason}")


def download(url, limit):
    # No local .curlrc, credentials or plaintext redirects.
    data = subprocess.check_output(
        ["curl", "--disable", "--silent", "--fail", "--location", "--proto", "=https",
         "--max-redirs", "4", "--max-time", "75", "--retry", "1", "--max-filesize",
         str(limit), url], timeout=160)
    require(0 < len(data) <= limit, "unexpected download size")
    return data


def docker(*args):
    env = os.environ.copy()
    for name in ("DOCKER_CONTEXT", "DOCKER_HOST", "DOCKER_TLS_VERIFY", "BUILDX_BUILDER"):
        env.pop(name, None)
    result = subprocess.run(["docker", "--host=unix:///var/run/docker.sock", *args],
                            env=env, capture_output=True, timeout=100 if args[0] == "build" else 25)
    require(result.returncode == 0, f"local Docker {args[0]} failed")
    return result.stdout.decode().strip()


def inspect(name, arch):
    result = docker("image", "inspect", "-f", "{{.Id}} {{.Os}}/{{.Architecture}}", name)
    image, target = result.split()
    require(re.fullmatch(r"sha256:[0-9a-f]{64}", image) and target == "linux/" + PLATFORMS[arch][0],
            "incorrect image or platform")
    return image


def sandbox(image, executable, *args):
    return docker("run", "--rm", "--network=none", "--read-only", "--cap-drop=ALL",
                  "--user=65534:65534", "--pids-limit=64", "--memory=256m",
                  "--security-opt=no-new-privileges", "--entrypoint", executable, image, *args)


def hashes(image):
    lines = sandbox(image, "/bin/busybox", "sha256sum", "/app/aether", "/app/warp-plus").splitlines()
    result = [line.split()[0] for line in lines]
    require(len(result) == 2 and all(re.fullmatch("[a-f0-9]{64}", value) for value in result),
            "cannot identify existing clients")
    return result


def pins(data, arch):
    parsed = {}
    for line in data.decode("ascii").splitlines():
        match = re.fullmatch(r"([a-f0-9]{64})  aether-linux-(aarch64|x86_64)-musl(\.tar\.gz)?", line)
        require(match, "unexpected manifest line")
        key = (match[2], bool(match[3]))
        require(key not in parsed, "duplicate manifest entry")
        parsed[key] = match[1]
    require(len(parsed) == 4, "incomplete manifest")
    return parsed[arch, True], parsed[arch, False]


def executable(data, digest, arch):
    binary = None
    with tarfile.open(fileobj=io.BytesIO(data), mode="r|gz") as archive:
        for index, member in enumerate(archive):
            require(index < 3 and member.isreg() and not member.issparse() and
                    0 < member.size <= LIMIT, "unexpected archive structure")
            if member.name == "aether":
                require(binary is None, "duplicate executable")
                binary = archive.extractfile(member).read()
            else:
                require(member.name in ("LICENSES/aether-LICENSE.txt", "LICENSES/THIRD-PARTY-NOTICES.txt"),
                        "unexpected archive member")
    require(binary and hashlib.sha256(binary).hexdigest() == digest and binary[:6] == b"\x7fELF\x02\x01"
            and int.from_bytes(binary[18:20], "little") == PLATFORMS[arch][1], "wrong executable")
    return binary


def smoke(image, version):
    require(sandbox(image, "/app/aether", "--version") == "aether " + version, "version mismatch")
    help_text = sandbox(image, "/app/aether", "--help")
    for option in ("--masque", "--h2", "--turbo", "--config", "--perf",
                   "AETHER_SOCKS", "AETHER_UPSTREAM", "AETHER_QUICK_RECONNECT"):
        require(option in help_text, "missing required CLI option")


def stage(revision, current_image):
    """Return a local image ID. Raise on validation failures without changing any service."""
    require(re.fullmatch("[0-9a-f]{40}", revision), "expected an approved full commit")
    require(re.fullmatch("sha256:[0-9a-f]{64}", current_image), "expected an immutable image ID")
    arch = platform.machine()
    require(arch in PLATFORMS and inspect(current_image, arch) == current_image, "unsupported platform")
    raw = f"https://raw.githubusercontent.com/{PROJECT}/{revision}/aether/"
    release = download(raw + "release.txt", 100).decode("ascii").strip()
    if release == "compose-assets-v1":
        return current_image  # Never downgrade to the legacy mirror.
    match = re.fullmatch(r"compose-assets-aether-(2\.[0-9]{1,4}\.[0-9]{1,4})", release)
    require(match, "unexpected release tag")
    version = match[1]
    archive_hash, client_hash = pins(download(raw + "assets.sha256", 1024), arch)
    installed, warp = hashes(current_image)
    if installed == client_hash:
        smoke(current_image, version)
        return current_image
    previous = sandbox(current_image, "/app/aether", "--version")
    require(re.fullmatch(r"aether 2\.[0-9]+\.[0-9]+", previous) and
            tuple(map(int, previous.split()[1].split("."))) < tuple(map(int, version.split("."))),
            "same-version replacement or downgrade")
    url = f"https://github.com/{PROJECT}/releases/download/{release}/aether-linux-{arch}-musl.tar.gz"
    data = download(url, LIMIT)
    require(hashlib.sha256(data).hexdigest() == archive_hash, "archive checksum")
    binary = executable(data, client_hash, arch)
    base_id = inspect(BASE, arch)
    with tempfile.TemporaryDirectory() as temp:
        path = Path(temp)
        (path / "aether").write_bytes(binary)
        (path / "Dockerfile").write_text(f"FROM {BASE}\nCOPY --chmod=0555 aether /app/aether\n")
        docker("build", "--pull=false", "--network=none", "--iidfile", str(path / "id"), temp)
        candidate = (path / "id").read_text().strip()
    require(re.fullmatch("sha256:[0-9a-f]{64}", candidate) and inspect(BASE, arch) == base_id
            and inspect(candidate, arch) == candidate, "image changed during staging")
    require(hashes(candidate) == [client_hash, warp], "client or WARP mismatch")
    smoke(candidate, version)
    return candidate
