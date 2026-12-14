"""Discover, repackage and promote Aether. Run at the repository root."""
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import tarfile

UPSTREAM = "CluvexStudio/Aether"
REPO = "NullRoute-Lab/tor-docker-compose"
ARCHES = {"x86_64": 62, "aarch64": 183}
TAG_PREFIX = "compose-assets-aether-"
BUNDLE = "aether-linux-{}-musl.tar.gz"
NOTICE = "LICENSES/THIRD-PARTY-NOTICES.txt"
LICENSE = "LICENSES/aether-LICENSE.txt"
MAX = 48 << 20
# A changed identity schema, uploader or release recipe requires a review.
POLICY = {
    "aether/src/config.rs": "4fe5dba5d7de86bc71e610ef6d89202927f687a2c668d9a1eba8c1157a1abe6f",
    ".github/workflows/release.yml": "3003d3d2ca03dc885c4db5582e43b2b200c273d8a03846b675ce77c69735497c",
    "LICENSE": "8486a10c4393cee1c25392769ddd3b2d6c242d6ec7928e1414efff7dfb2f07ef",
}
INITIAL = {
    "revision": "88393a60b4976f334446ce59f125fa7426fa4ec7",
    "source": "95d46c307d8f607790ed707c3ab1bce12128e2575273ba69a014cf9ac02d8653",
    "x86_64": "83e4461c42ce063cfa89e0c3ba4bebfbd9509fae539ca9b234c32bc3a574d465",
    "aarch64": "9641ad3fb918a67c0417ea4d64e352d348372f11027e84ebb4e17dc8e02c92f8",
}


def check(condition, reason):
    if not condition:
        raise ValueError(f"{reason}. Review required")


def sha(data):
    return hashlib.sha256(data).hexdigest()


def api(path):
    raw = subprocess.check_output(["gh", "api", f"repos/{UPSTREAM}/{path}"], timeout=45)
    return json.loads(raw)


def fetch(url, expected=None):
    raw = subprocess.check_output([
        "curl", "--disable", "--proto", "=https", "--fail", "--silent", "--location",
        "--max-redirs", "4", "--max-time", "90", "--max-filesize", str(MAX),
        "--retry", "2", "--retry-max-time", "100", url,
    ], timeout=200)
    check(0 < len(raw) <= MAX and (not expected or sha(raw) == expected), "download mismatch")
    return raw


def select(version):
    check(re.fullmatch(r"2\.(?:0|[1-9]\d{0,3})\.(?:0|[1-9]\d{0,3})", version), "unstable or major release")
    return tuple(map(int, version.split(".")))


def unpack(blob, files):
    result = {}
    total = 0
    with tarfile.open(fileobj=io.BytesIO(blob), mode="r|gz") as archive:
        for index, member in enumerate(archive):
            total += member.size
            check(index < 12000 and 0 <= member.size <= MAX and total < 160 << 20, "archive size")
            if member.name in files:
                check(member.isreg() and not member.issparse() and member.name not in result, "archive type")
                result[member.name] = archive.extractfile(member).read()
    check(result.keys() == set(files), "incomplete archive")
    return result


def repack(bundle, arch):
    # Avoid distributing optional carrier binaries. Never extract paths from the archive.
    names = ("aether", NOTICE, LICENSE)
    files = unpack(bundle, names)
    binary = files["aether"]
    check(binary[:6] == b"\x7fELF\x02\x01" and
          int.from_bytes(binary[18:20], "little") == ARCHES[arch], "binary platform")
    check(sha(files[LICENSE]) == POLICY["LICENSE"] and len(files[NOTICE]) > 1024, "license")
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode="w", format=tarfile.USTAR_FORMAT) as archive:
        for name in names:
            meta = tarfile.TarInfo(name)
            meta.mode = 0o755 if name == "aether" else 0o644
            meta.size = len(files[name])
            archive.addfile(meta, io.BytesIO(files[name]))
    return subprocess.check_output(["gzip", "-n", "-9"], input=output.getvalue(), timeout=45)


def verify_legacy():
    # Keep historical archives addressable without changing or republishing v1.
    for repo, tag, lock in ((REPO, "compose-assets-v1", "assets/mirror.lock"),
                            ("NullRoute-Lab/tor-conjure", "v0.1.0-arm1", "multitor/conjure.sha256")):
        data = json.loads(subprocess.check_output(
            ["gh", "api", f"repos/{repo}/releases/tags/{tag}"], timeout=45))
        digests = {a["name"]: a["digest"] for a in data["assets"]}
        for line in Path(lock).read_text().splitlines():
            digest, name, *_ = line.split()
            check(digests[name] == "sha256:" + digest, "unexpected historical release bytes")


def prepare(out):
    verify_legacy()
    repo = json.loads(subprocess.check_output(["gh", "api", f"repos/{UPSTREAM}"], timeout=45))
    check(repo["id"] == 1300584797 and repo["owner"]["id"] == 125141320
          and repo["license"]["spdx_id"] == "AGPL-3.0", "publisher or license")
    release = api("releases/latest")
    tag = release["tag_name"]
    check(tag.startswith("v") and not release["prerelease"] and not release["draft"]
          and release["author"]["id"] == 41898282, "release author or stability")
    version = tag[1:]
    current = Path("aether/release.txt").read_text().strip()
    previous = "2.5.0" if current == "compose-assets-v1" else current.removeprefix(TAG_PREFIX)
    check(select(version) >= select(previous), "version rollback")
    revision = api(f"commits/{tag}")["sha"]
    check(re.fullmatch("[a-f0-9]{40}", revision), "source revision")
    runs = api(f"actions/runs?head_sha={revision}&event=push")["workflow_runs"]
    builds = [r for r in runs if r["head_branch"] == tag and r["conclusion"] == "success"
              and r["head_repository"]["id"] == repo["id"] and r["actor"]["id"] == repo["owner"]["id"]
              and r["path"] == ".github/workflows/release.yml"]
    check(len(builds) == 1, "unknown release workflow")
    digests = {}
    for name in ["SHA256SUMS.txt"] + [BUNDLE.format(a) for a in ARCHES]:
        asset, = [a for a in release["assets"] if a["name"] == name]
        check(asset["uploader"]["id"] == 41898282 and asset["state"] == "uploaded"
              and 0 < asset["size"] < MAX and re.fullmatch("sha256:[a-f0-9]{64}", asset["digest"]),
              "asset provenance")
        digests[name] = asset["digest"][7:]
    origin = f"https://github.com/{UPSTREAM}/releases/download/{tag}/"
    sums = fetch(origin + "SHA256SUMS.txt", digests["SHA256SUMS.txt"]).decode().splitlines()
    source_url = f"https://codeload.github.com/{UPSTREAM}/tar.gz/{revision}"
    source = fetch(source_url)
    root = f"Aether-{revision}/"
    inspected = unpack(source, [root + name for name in POLICY])
    for name, digest in POLICY.items():
        check(sha(inspected[root + name]) == digest, f"changed {name}")
    inputs = {"source": sha(source), "revision": revision}
    for arch in ARCHES:
        name = BUNDLE.format(arch)
        lines = [line.split() for line in sums if line.split()[-1:] == [name]]
        check(lines == [[digests[name], name]], "publisher checksum")
        inputs[arch] = digests[name]
    if version == "2.5.0":
        check(inputs == INITIAL, "changed reviewed inputs")
    (out / f"aether-{version}-source.tar.gz").write_bytes(source)
    for arch in ARCHES:
        name = BUNDLE.format(arch)
        (out / name).write_bytes(repack(fetch(origin + name, digests[name]), arch))
    provenance = {
        "origin": origin, "source": source_url, "workflow_run": builds[0]["id"],
        "upstream_sha256": digests, "inputs": inputs, "license": "AGPL-3.0",
        "packaging": "Unmodified aether with its LICENSES, optional pt binaries excluded",
    }
    (out / "PROVENANCE.json").write_text(json.dumps(provenance, indent=2, sort_keys=True) + "\n")
    sums = "".join(f"{sha(f.read_bytes())}  {f.name}\n" for f in sorted(out.iterdir()))
    (out / "SHA256SUMS").write_text(sums)
    return version, sha(sums.encode())


def verify_release(out, tag):
    result = subprocess.check_output(["gh", "release", "view", tag, "-R", REPO,
                                      "--json", "assets,isDraft"], timeout=45)
    data = json.loads(result)
    assets = {item["name"]: item["digest"] for item in data["assets"]}
    expected = {p.name: "sha256:" + sha(p.read_bytes()) for p in out.iterdir()}
    check(assets == expected, "release mismatch, existing bytes will not be replaced")
    return data["isDraft"]


def publish(out, version, digest):
    tag = TAG_PREFIX + version
    check(os.environ["GITHUB_REPOSITORY"] == REPO and os.environ["GITHUB_REF"] == "refs/heads/main",
          "unexpected promotion target")
    check(digest == os.environ["TESTED_SHA"], "changed downloads after smoke tests")
    exists = subprocess.run(["gh", "release", "view", tag, "-R", REPO], stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, timeout=45).returncode == 0
    if not exists:
        subprocess.run(["gh", "release", "create", tag, "-R", REPO, "--draft", "--latest=false",
                        "--target", os.environ["GITHUB_SHA"], "--title", f"Aether {version}",
                        "--notes", "Linux musl client and notices, upstream source and provenance.",
                        *sorted(map(str, out.iterdir()))], check=True, timeout=180)
    if verify_release(out, tag):
        subprocess.run(["gh", "release", "edit", tag, "-R", REPO, "--draft=false", "--latest=false"],
                       check=True, timeout=45)
        check(not verify_release(out, tag), "still draft")
    manifest = "".join(f"{sha((out / name).read_bytes())}  {name}\n"
                       for name in (BUNDLE.format(a) for a in ARCHES))
    for arch in ARCHES:
        binary = unpack((out / BUNDLE.format(arch)).read_bytes(), ["aether"])["aether"]
        manifest += f"{sha(binary)}  aether-linux-{arch}-musl\n"
    Path("aether/assets.sha256").write_text(manifest)
    Path("aether/release.txt").write_text(tag + "\n")
    Path("assets/aether.lock").write_text((out / "PROVENANCE.json").read_text())


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["stage", "promote"])
    parser.add_argument("directory", type=Path)
    args = parser.parse_args()
    args.directory.mkdir(mode=0o700, exist_ok=False)
    version, digest = prepare(args.directory)
    if args.command == "promote":
        publish(args.directory, version, digest)
    else:
        print(f"version={version}\nsha={digest}")


if __name__ == "__main__":
    main()
