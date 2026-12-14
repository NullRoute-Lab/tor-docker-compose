"""Verify a reviewed WARP Plus release and stage a local image without identities.

Promote both ZIP checksums in warp/assets.sha256 and both executable digests in
warp/release.lock at one reviewed commit. Preserve the v1 mirror. New release
tags must use compose-assets-warp-X.Y.Z and contain both upstream ZIP files.
The caller owns intent checks, isolated cache migration and health rollback.
"""
import hashlib
import io
from pathlib import Path
import platform
import re
import stat
import tempfile
import zipfile

if __package__:
    from . import weekly_aether as local
else:
    import weekly_aether as local

VERSION = r"1\.(?:0|[1-9][0-9]{0,3})\.(?:0|[1-9][0-9]{0,3})"
IMAGE = r"sha256:[0-9a-f]{64}"
PLATFORMS = {"amd64", "arm64"}


def require(condition, reason):
    if not condition:
        raise ValueError(f"WARP staging stopped: {reason}")


def pins(lock, checksums, arch):
    lines = lock.decode("ascii").splitlines()
    require(len(lines) == 3, "incomplete release lock")
    match = re.fullmatch(f"({VERSION}) ([A-Za-z0-9.-]+)", lines[0])
    require(match, "expected a stable version")
    version, tag = match.groups()
    expected = "compose-assets-v1" if version == "1.2.6" else f"compose-assets-warp-{version}"
    require(tag == expected, "release tag mismatch")
    raw, archives = {}, {}
    for line in lines[1:]:
        entry = re.fullmatch(r"([0-9a-f]{64})  warp-plus_linux-(amd64|arm64)", line)
        require(entry and entry[2] not in raw, "invalid executable pin")
        raw[entry[2]] = entry[1]
    for line in checksums.decode("ascii").splitlines():
        if re.fullmatch(r"[0-9a-f]{64}  tun2socks-linux-(amd64|arm64)\.zip", line):
            continue
        entry = re.fullmatch(r"([0-9a-f]{64})  warp-plus_linux-(amd64|arm64)\.zip", line)
        require(entry and entry[2] not in archives, "invalid archive pin")
        archives[entry[2]] = entry[1]
    require(raw.keys() == archives.keys() == PLATFORMS and arch in PLATFORMS, "missing platform")
    return version, tag, archives[arch], raw[arch]


def executable(data, digest, machine):
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        entries = archive.infolist()
        require(len(entries) == 3 and {e.filename for e in entries} == {"warp-plus", "README.md", "LICENSE"},
                "unexpected ZIP layout")
        for entry in entries:
            require(entry.orig_filename == entry.filename and stat.S_ISREG(entry.external_attr >> 16)
                    and 0 < entry.file_size <= local.LIMIT and not entry.flag_bits & 1, "invalid ZIP member")
        binary = archive.read("warp-plus")
    require(hashlib.sha256(binary).hexdigest() == digest and binary[:6] == b"\x7fELF\x02\x01"
            and int.from_bytes(binary[18:20], "little") == local.PLATFORMS[machine][1],
            "executable hash or platform mismatch")
    return binary


def cli(image, *args):
    # The publisher writes version and usage to stderr. No host paths,
    # credentials, cache or network are attached to a smoke-test container.
    return local.sandbox(image, "/bin/sh", "-c", 'exec /app/warp-plus "$@" 2>&1', "warp-plus", *args)


def installed_version(image):
    match = re.fullmatch(rf"(?:refs/tags/)?v?({VERSION})", cli(image, "version"))
    require(match, "unknown installed version")
    return match[1]


def smoke(image):
    usage = cli(image, "-4", "--bind", "127.0.0.1:8086", "--cache-dir", "/config", "--help")
    for option in ("-4", "--bind", "--cache-dir", "--endpoint", "--wgconf"):
        require(option in usage.split(), "missing required CLI flag")


def stage(revision, current_image):
    """Return a verified local image ID. Never start, stop or alter the deployed service."""
    require(re.fullmatch(r"[a-f0-9]{40}", revision), "expected an approved full commit")
    require(re.fullmatch(IMAGE, current_image), "expected immutable image ID")
    machine = platform.machine()
    require(machine in local.PLATFORMS and local.inspect(current_image, machine) == current_image,
            "unsupported platform")
    arch = local.PLATFORMS[machine][0]
    raw = f"https://raw.githubusercontent.com/{local.PROJECT}/{revision}/warp/"
    version, tag, archive_digest, digest = pins(
        local.download(raw + "release.lock", 512), local.download(raw + "assets.sha256", 1024), arch)
    aether, previous = local.hashes(current_image)
    installed = installed_version(current_image)
    if previous == digest:
        require(installed == version, "same executable, different version")
        smoke(current_image)
        return current_image
    require(tuple(map(int, installed.split("."))) < tuple(map(int, version.split("."))),
            "same-version replacement or downgrade")
    url = f"https://github.com/{local.PROJECT}/releases/download/{tag}/warp-plus_linux-{arch}.zip"
    data = local.download(url, local.LIMIT)
    require(hashlib.sha256(data).hexdigest() == archive_digest, "archive checksum")
    binary = executable(data, digest, machine)
    base = local.inspect(local.BASE, machine)
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory)
        (path / "warp-plus").write_bytes(binary)
        (path / "Dockerfile").write_text(
            f"FROM {local.BASE}\nCOPY --chmod=0555 warp-plus /app/warp-plus\n")
        local.docker("build", "--pull=false", "--network=none", "--iidfile", str(path / "id"), directory)
        candidate = (path / "id").read_text().strip()
    require(re.fullmatch(IMAGE, candidate) and local.inspect(local.BASE, machine) == base
            and local.inspect(candidate, machine) == candidate, "image changed during staging")
    require(local.hashes(candidate) == [aether, digest] and installed_version(candidate) == version,
            "client mismatch")
    smoke(candidate)
    return candidate
