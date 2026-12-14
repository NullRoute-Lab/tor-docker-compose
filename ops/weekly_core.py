"""Stage approved native MultiTor and Conjure changes without touching live services."""
import hashlib
import io
import json
from pathlib import Path
import platform
import re
import shutil
import subprocess
import tarfile
import tempfile
import zlib

import weekly_aether as common

COMPOSE = "NullRoute-Lab/tor-docker-compose"
CORE = "NullRoute-Lab/multitor"
CONJURE = "NullRoute-Lab/tor-conjure"
REVISION = "org.opencontainers.image.revision"
PLUGIN = "/usr/bin/conjure-client"
COMMIT = re.compile(r"[0-9a-f]{40}")
PIN = re.compile(r"sha256:[0-9a-f]{64}")
TAG = r"v[0-9]+\.[0-9]+\.[0-9]+(?:-arm[0-9]+)?"
ASSET = "conjure-client-linux-{}-musl"
FIRST_TAG = "v0.1.0-arm1"
# Default to review for a changed entry point or a new dependency.
FILES = frozenset("""
bin/multitor
lib/CheckConn lib/CheckProxyProcess lib/CheckTorHealth lib/CreateCustomLbProcess
lib/CreateProxyProcess lib/CreateTorDirectory lib/CreateTorProcess lib/CreateWebProxyProcess
lib/DestroyProcess lib/GetTorProcess lib/OutputGen lib/RestartTorInstance
lib/custom_lb.py lib/identity.py lib/probes.py lib/reload_idle.py
src/__init__ src/helpers src/import src/settings
tests/test_custom_lb.py tests/test_managed_process.sh
""".split())
SKIP = frozenset(("lib/custom_lb_inefficient.py", "lib/custom_lb_queue.py"))


def check(ok, message):
    if not ok:
        raise ValueError("MultiTor staging stopped: " + message)


def api(project, endpoint):
    path = f"repos/{project}/{endpoint}"
    try:
        raw = common.download("https://api.github.com/" + path, 2 << 20)
    except subprocess.CalledProcessError as exc:
        # A shared public IP may exhaust the anonymous quota. Use only the
        # host's existing GitHub CLI account, if available. Never share tokens.
        if exc.returncode != 22 or not shutil.which("gh"):
            raise
        raw = subprocess.run(["gh", "api", "--hostname", "github.com", path], check=True,
                             capture_output=True, timeout=40).stdout
        check(0 < len(raw) <= 2 << 20, "unexpected API response size")
    return json.loads(raw)


def approved(project, sha, branch):
    """Only accept default branch commits. Never accept an arbitrary fork SHA."""
    head = api(project, "commits/" + branch)
    if sha == head["sha"]:
        commit = head
    else:
        check(project == CORE, "Compose default branch moved")
        comparison = api(project, f"compare/{sha}...{branch}?per_page=1")
        check(comparison["status"] == "ahead" and comparison["base_commit"]["sha"] == sha,
              "pin is outside the default branch")
        commit = comparison["base_commit"]
    # A merge may sign exactly the tree of its reviewed second parent.
    exact_merge = (head["commit"]["tree"]["sha"] == commit["commit"]["tree"]["sha"]
                   and head["commit"]["verification"]["verified"])
    if not exact_merge and not commit["commit"]["verification"]["verified"]:
        if project == COMPOSE:
            # A later asset-only bot commit can leave the entire reviewed
            # MultiTor subtree untouched. Compare object IDs, not filenames.
            def multitor_tree(tree):
                result = api(COMPOSE, "git/trees/" + tree)
                check(not result["truncated"], "incomplete Compose tree")
                return next(item["sha"] for item in result["tree"]
                            if item["path"] == "multitor" and item["type"] == "tree")
            signed = next((item for item in api(COMPOSE, f"commits?sha={sha}&per_page=10")
                           if item["commit"]["verification"]["verified"]), None)
            check(signed and multitor_tree(signed["commit"]["tree"]["sha"]) ==
                  multitor_tree(commit["commit"]["tree"]["sha"]), "unsigned Compose promotion")
            return commit["commit"]["tree"]["sha"]
        runs = api(project, f"actions/workflows/offline.yml/runs?head_sha={sha}&per_page=20")
        check(any(r["head_sha"] == sha and r["head_branch"] == branch
                  and r["event"] in ("push", "workflow_dispatch")
                  and r["head_repository"]["full_name"] == project
                  and r["conclusion"] == "success" for r in runs["workflow_runs"]),
              "missing default-branch regression evidence")
    tree = commit["commit"]["tree"]["sha"]
    check(COMMIT.fullmatch(tree), "bad Git tree")
    return tree


def pins(dockerfile, manifest):
    lines = dockerfile.decode("utf-8").splitlines()
    args = [line for line in lines if re.match(r"(?i)^\s*ARG\s+MULTITOR_REV\b", line)]
    check(len(args) == 1 and re.fullmatch(r"ARG MULTITOR_REV=[a-f0-9]{40}", args[0]),
          "ambiguous core revision")
    urls = [line.strip() for line in lines if "/tor-conjure/releases/download/" in line]
    prefix = 'wget -O "$asset" "https://github.com/' + CONJURE + '/releases/download/'
    check(len(urls) == 1 and urls[0].startswith(prefix), "unexpected Conjure source")
    tag, _, suffix = urls[0][len(prefix):].partition("/")
    check(re.fullmatch(TAG, tag) and suffix == '$asset"; ' + chr(92), "unexpected Conjure tag")
    hashes = {}
    for line in manifest.decode("ascii").splitlines():
        m = re.fullmatch(r"([a-f0-9]{64})  conjure-client-linux-(amd64|arm64)-musl", line)
        check(m and m[2] not in hashes, "invalid Conjure checksums")
        hashes[m[2]] = m[1]
    check(len(hashes) == 2, "incomplete Conjure checksums")
    return args[0].split("=")[1], tag, hashes


def release(tag, previous, hashes, machine):
    def version(value):
        check(re.fullmatch(TAG, value), "unknown installed release")
        return tuple(map(int, re.findall(r"[0-9]+", value)))
    check(version(tag) > version(previous), "replaced or downgraded release")
    info = api(CONJURE, "releases/tags/" + tag)
    check(info["tag_name"] == tag and not info["draft"] and not info["prerelease"],
          "unstable release")
    for arch, checksum in hashes.items():
        assets = [a for a in info["assets"] if a["name"] == ASSET.format(arch)]
        check(len(assets) == 1 and assets[0]["digest"] == "sha256:" + checksum
              and assets[0]["state"] == "uploaded", "release digest mismatch")
    arch, elf = common.PLATFORMS[machine]
    data = common.download(f"https://github.com/{CONJURE}/releases/download/{tag}/" +
                           ASSET.format(arch), 32 << 20)
    check(hashlib.sha256(data).hexdigest() == hashes[arch] and data[:6] == b"\x7fELF\x02\x01"
          and int.from_bytes(data[18:20], "little") == elf, "incorrect Conjure binary")
    return data


def source(sha, tree, root):
    """Only extract regular allowlisted files matching the approved Git blobs."""
    listing = api(CORE, f"git/trees/{tree}?recursive=1")
    check(listing["sha"] == tree and not listing["truncated"], "incomplete source tree")
    entries = {item["path"]: item for item in listing["tree"]}
    for name, item in entries.items():
        if name.startswith(("bin/", "lib/", "src/")):
            check(name in FILES or name in SKIP, "new runtime path needs review")
    data = common.download(f"https://codeload.github.com/{CORE}/tar.gz/{sha}", 4 << 20)
    inflater = zlib.decompressobj(31)
    raw = inflater.decompress(data, 12 << 20)
    check(inflater.eof and not inflater.unused_data, "oversized or corrupt archive")
    seen = set()
    with tarfile.open(fileobj=io.BytesIO(raw), mode="r:") as archive:
        for index, member in enumerate(archive):
            prefix = f"multitor-{sha}/"
            check(index < 512 and (member.name == prefix[:-1] or member.name.startswith(prefix))
                  and ".." not in member.name.split("/") and (member.isdir() or member.isreg())
                  and not member.issparse(), "unsafe archive entry")
            name = member.name[len(prefix):]
            if name not in FILES:
                continue
            item = entries[name]
            check(name not in seen and member.isreg() and 0 < member.size <= 512 << 10
                  and item["type"] == "blob" and item["mode"] in ("100644", "100755")
                  and item["size"] == member.size, "unexpected source file")
            data = archive.extractfile(member).read()
            blob = hashlib.sha1(f"blob {len(data)}\0".encode() + data).hexdigest()
            check(blob == item["sha"], "mismatched source blob")
            dest = root / name
            dest.parent.mkdir(exist_ok=True)
            dest.write_bytes(data)
            seen.add(name)
    check(seen == FILES, "missing required runtime or test files")


def installed(image, machine):
    check(PIN.fullmatch(image), "expected immutable image ID")
    info = json.loads(common.docker("image", "inspect", image))[0]
    check(info["Id"] == image and info["Os"] == "linux" and not info["Config"].get("OnBuild")
          and info["Architecture"] == common.PLATFORMS[machine][0], "unsafe or foreign image")
    labels = info["Config"]["Labels"]
    rev = labels[REVISION]
    check(COMMIT.fullmatch(rev), "unversioned core")
    digest = common.sandbox(image, "/bin/busybox", "sha256sum", PLUGIN).split()[0]
    check(PIN.fullmatch("sha256:" + digest), "unversioned plugin")
    return rev, labels.get("org.nullroute.conjure", FIRST_TAG), digest


def smoke(image, new_core):
    # No live mounts, credentials, network, extra privileges or host-executed source.
    script = """
    tor --version >/dev/null
    test -x /usr/local/bin/multitor
    TOR_PT_MANAGED_TRANSPORT_VER=1 TOR_PT_CLIENT_TRANSPORTS=conjure \
      TOR_PT_STATE_LOCATION=/tmp/ timeout 3 conjure-client </dev/null >/tmp/plugin 2>/dev/null || :
    grep -qx 'VERSION 1' /tmp/plugin
    grep -q "^CMETHOD conjure socks5 " /tmp/plugin
    grep -qx 'CMETHODS DONE' /tmp/plugin
    """
    if new_core:
        script += """
        bash -n bin/multitor
        python3 -B -m unittest discover -s tests
        bash tests/test_managed_process.sh
        """
    common.docker("run", "--rm", "--pull=never", "--network=none", "--read-only",
                  "--cap-drop=ALL", "--security-opt=no-new-privileges", "--user=65534:65534",
                  "--pids-limit=96", "--memory=256m", "--cpus=1",
                  "--tmpfs=/tmp:size=32m,mode=1777", "--log-driver=none",
                  "--entrypoint", "/bin/sh", image, "-ec", script)


def stage(revision, current_image):
    """Return the installed ID on no-op or a verified untagged local image ID."""
    check(COMMIT.fullmatch(revision), "expected immutable Compose revision")
    machine = platform.machine()
    check(machine in common.PLATFORMS, "unsupported platform")
    arch = common.PLATFORMS[machine][0]
    previous, old_tag, old_hash = installed(current_image, machine)
    raw = f"https://raw.githubusercontent.com/{COMPOSE}/{revision}/multitor/"
    sha, tag, hashes = pins(common.download(raw + "Dockerfile", 32768),
                            common.download(raw + "conjure.sha256", 1024))
    if sha == previous and hashes[arch] == old_hash:
        return current_image
    approved(COMPOSE, revision, "main")
    changed = sha != previous
    if changed:
        tree = approved(CORE, sha, "master")
        compare = api(CORE, f"compare/{previous}...{sha}?per_page=1")
        check(compare["status"] == "ahead" and compare["base_commit"]["sha"] == previous,
              "downgrade or unrelated history")
        if tree == compare["base_commit"]["commit"]["tree"]["sha"]:
            changed = False  # Same bytes under a merge commit.
            if hashes[arch] == old_hash:
                return current_image
    check(shutil.disk_usage(Path.home()).free > 512 << 20, "low recovery space")
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        # A local immutable-ID-derived tag keeps the working image available.
        base = "recovery/multitor2:" + current_image[7:]
        recipe = [f"FROM {base}", "WORKDIR /usr/src/app"]
        if changed:
            source(sha, tree, root)
            recipe.extend(["RUN rm -rf bin lib src tests",
                           "COPY --chmod=0755 bin bin", "COPY --chmod=0755 lib lib",
                           "COPY --chmod=0755 src src", "COPY --chmod=0755 tests tests"])
        if old_hash != hashes[arch]:
            (root / "conjure").write_bytes(release(tag, old_tag, hashes, machine))
            recipe.append("COPY --chmod=0555 conjure " + PLUGIN)
        else:
            tag = old_tag
        check(re.fullmatch(TAG, tag), "invalid release label")
        recipe.append(f"LABEL {REVISION}={sha} org.nullroute.conjure={tag}")
        (root / "Dockerfile").write_text("\n".join(recipe) + "\n")
        common.docker("tag", current_image, base)
        check(common.inspect(base, machine) == current_image, "base image changed")
        common.docker("build", "--network=none", "--pull=false", "--iidfile", str(root / "id"), tmp)
        candidate = (root / "id").read_text().strip()
        check(common.inspect(base, machine) == current_image and
              installed(candidate, machine) == (sha, tag, hashes[arch]), "candidate mismatch")
        smoke(candidate, changed)
        return candidate
