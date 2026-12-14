"""Offline staging policy tests. No registry, service or credentials required."""
import gzip
import io
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ops"))
import weekly_core as core


SHA = "a" * 40
OTHER = "b" * 40
IMAGE = "sha256:" + "7" * 64
PINS = {"amd64": "1" * 64, "arm64": "2" * 64}
MANIFEST = "".join(f"{v}  {core.ASSET.format(k)}\n" for k, v in PINS.items()).encode()
RECIPE = (f'ARG MULTITOR_REV={SHA}\n'
          'wget -O "$asset" "https://github.com/NullRoute-Lab/tor-conjure/releases/download/'
          'v0.1.0-arm1/$asset"; ' + chr(92)).encode()


class WeeklyCoreTests(unittest.TestCase):
    def test_pins_and_corruption(self):
        self.assertEqual(core.pins(RECIPE, MANIFEST), (SHA, "v0.1.0-arm1", PINS))
        for recipe, pins in (
            (RECIPE + b"\n" + RECIPE, MANIFEST),
            (RECIPE.replace(b"NullRoute-Lab", b"unreviewed"), MANIFEST),
            (RECIPE.replace(b"v0.", b"../v0."), MANIFEST),
            (RECIPE.replace(SHA.encode(), b"latest"), MANIFEST),
            (RECIPE, MANIFEST.splitlines()[0]),
            (RECIPE, MANIFEST + MANIFEST),
        ):
            with self.assertRaises(ValueError):
                core.pins(recipe, pins)

    def test_noop_only_two_pin_files(self):
        for machine, (arch, _) in core.common.PLATFORMS.items():
            with (patch.object(core.platform, "machine", return_value=machine),
                  patch.object(core, "installed", return_value=(SHA, core.FIRST_TAG, PINS[arch])),
                  patch.object(core.common, "download", side_effect=[RECIPE, MANIFEST]) as download,
                  patch.object(core.common, "docker") as docker):
                self.assertEqual(core.stage(OTHER, IMAGE), IMAGE)
                docker.assert_not_called()
                self.assertEqual(download.call_count, 2)

    def test_unchanged_merge_tree_skips_source_and_build(self):
        compare = {"status": "ahead", "base_commit": {"sha": OTHER, "commit": {"tree": {"sha": SHA}}}}
        with (patch.object(core.platform, "machine", return_value="x86_64"),
              patch.object(core, "installed", return_value=(OTHER, core.FIRST_TAG, PINS["amd64"])),
              patch.object(core.common, "download", side_effect=[RECIPE, MANIFEST]),
              patch.object(core, "approved", return_value=SHA),
              patch.object(core, "api", return_value=compare),
              patch.object(core.common, "docker") as docker):
            self.assertEqual(core.stage(OTHER, IMAGE), IMAGE)
            docker.assert_not_called()

    def test_failed_download_leaves_image_untouched(self):
        with (patch.object(core, "installed", return_value=(SHA, core.FIRST_TAG, PINS["amd64"])),
              patch.object(core.common, "download", side_effect=TimeoutError),
              patch.object(core.common, "docker") as docker):
            with self.assertRaises(TimeoutError):
                core.stage(OTHER, IMAGE)
            docker.assert_not_called()

    def test_org_evidence_must_match_head(self):
        commit = {"sha": SHA, "commit": {"verification": {"verified": False}, "tree": {"sha": OTHER}}}
        run = dict(head_sha=SHA, head_branch="master", event="push", conclusion="success",
                   head_repository={"full_name": core.CORE})
        for update in [dict(head_sha=OTHER), dict(head_branch="other"), dict(event="pull_request"),
                       dict(conclusion="failure"), dict(head_repository={"full_name": "other"})]:
            result = dict(workflow_runs=[dict(run, **update)])
            with patch.object(core, "api", side_effect=[commit, result]), self.assertRaises(ValueError):
                core.approved(core.CORE, SHA, "master")
        with patch.object(core, "api", side_effect=[commit, dict(workflow_runs=[run])]):
            self.assertEqual(core.approved(core.CORE, SHA, "master"), OTHER)

    def test_block_retag_and_release_digest_mismatch(self):
        with self.assertRaises(ValueError):
            core.release(core.FIRST_TAG, core.FIRST_TAG, PINS, "aarch64")
        version = "v0.2.0"
        release = dict(tag_name=version, draft=False, prerelease=False,
                       assets=[dict(name=core.ASSET.format(k), state="uploaded", digest=IMAGE) for k in PINS])
        with patch.object(core, "api", return_value=release), self.assertRaises(ValueError):
            core.release(version, core.FIRST_TAG, PINS, "x86_64")

    def test_source_refuses_symlink_traversal_and_unlisted_runtime(self):
        root = f"multitor-{SHA}/"
        for name, kind in [(root + "lib/abc", tarfile.SYMTYPE),
                           (root + "../outside", tarfile.REGTYPE),
                           (root + "src/unexpected", tarfile.REGTYPE)]:
            data = io.BytesIO()
            with tarfile.open(fileobj=data, mode="w") as archive:
                item = tarfile.TarInfo(name)
                item.type = kind
                archive.addfile(item)
            tree = dict(sha=OTHER, truncated=False, tree=[])
            if name.endswith("unexpected"):
                tree["tree"].append({"path": "src/unexpected"})
            with (tempfile.TemporaryDirectory() as directory, patch.object(core, "api", return_value=tree),
                  patch.object(core.common, "download", return_value=gzip.compress(data.getvalue())),
                  self.assertRaises(ValueError)):
                core.source(SHA, OTHER, Path(directory))


if __name__ == "__main__":
    unittest.main()
