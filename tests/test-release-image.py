#!/usr/bin/env python3
"""Run offline with python3 tests/test-release-image.py.

Optionally set BUILDX_ARCHIVE to an amd64 tar from the OCI-enabled Docker
exporter and BUILDX_IMAGE_ID to its docker load/inspect image ID. Set
BUILDX_OCI_ONLY_ARCHIVE to check rejection of a real OCI-only amd64 export.
"""

import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/release-image.py"
SCOPE = ("v1.2.3", "0123456789abcdef0123456789abcdef01234567", "1000", "2")
INDEX = "application/vnd.oci.image.index.v1+json"
MANIFEST = "application/vnd.oci.image.manifest.v1+json"
CONFIG = "application/vnd.oci.image.config.v1+json"
LAYER = "application/vnd.oci.image.layer.v1.tar+gzip"
REF = "org.opencontainers.image.ref.name"


def sha(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


# The tiny optional Buildx fixtures also use this stand-in; neither ships a JAR.
JAR_DIGEST = sha(b"offline fixture JAR")


def blob(digest):
    return digest.replace("sha256:", "blobs/sha256/")


def encode(obj):
    return json.dumps(obj).encode() + b"\n"


def write_tar(path, members, *, extra=()):
    def add(archive, name, data):
        info = tarfile.TarInfo(name)
        info.size = len(data)
        archive.addfile(info, io.BytesIO(data))

    with tarfile.open(path, "w", format=tarfile.USTAR_FORMAT) as archive:
        for name in ("blobs", "blobs/sha256"):
            info = tarfile.TarInfo(name)
            info.type = tarfile.DIRTYPE
            archive.addfile(info)
        for name, data in sorted(members.items()):
            add(archive, name, data)
        for member in extra:
            if isinstance(member, tarfile.TarInfo):
                archive.addfile(member)
            else:
                add(archive, member, members[member])


def image_fixture(arch, *, config_arch=None, layer_type=LAYER, size_delta=0,
                  variant=None):
    members = {}

    def descriptor(media_type, data):
        digest = sha(data)
        members[blob(digest)] = data
        return {"mediaType": media_type, "digest": digest, "size": len(data)}

    layers = []
    diff_ids = []
    # The first layer is identical across architectures; the second is unique.
    for marker in (b"shared", arch.encode()):
        layer = io.BytesIO()
        with tarfile.open(fileobj=layer, mode="w") as archive:
            info = tarfile.TarInfo("marker")
            info.size = len(marker)
            archive.addfile(info, io.BytesIO(marker))
        contents = layer.getvalue()
        diff_ids.append(sha(contents))
        layers.append(descriptor(layer_type, gzip.compress(contents, mtime=0)))
    layers[-1]["size"] += size_delta
    platform = {"architecture": arch, "os": "linux"}
    if variant is not None:
        platform["variant"] = variant
    config = descriptor(CONFIG, encode({
        **platform, "architecture": config_arch or arch,
        "rootfs": {"type": "layers", "diff_ids": diff_ids}, "config": {},
    }))
    manifest = descriptor(MANIFEST, encode({
        "schemaVersion": 2, "mediaType": MANIFEST, "config": config, "layers": layers,
    }))
    members["index.json"] = encode({"schemaVersion": 2, "mediaType": INDEX, "manifests": [{
        **manifest, "platform": platform,
        "annotations": {REF: "local", "io.containerd.image.name": "docker.io/library/test:local"},
    }]})
    members["manifest.json"] = encode([{
        "Config": blob(config["digest"]), "RepoTags": ["test:local"],
        "Layers": [blob(layer["digest"]) for layer in layers],
    }])
    members["oci-layout"] = encode({"imageLayoutVersion": "1.0.0"})
    return members, config["digest"]


class ReleaseImageTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.layout = self.root / "layout"
        self.artifacts = self.root / "artifacts"
        self.archives = {}
        self.members = {}
        self.ids = {}
        for arch, variant in (("amd64", None), ("arm64", "v8")):
            path = self.artifacts / arch / "image.tar"
            path.parent.mkdir(parents=True)
            self.archives[arch] = path
            self.members[arch], self.ids[arch] = image_fixture(arch, variant=variant)
            write_tar(path, self.members[arch])

    def cli(self, *args):
        return subprocess.run([sys.executable, SCRIPT, *args], capture_output=True, text=True)

    def record(self, arch, *, image_id=None, jar_digest=JAR_DIGEST, expected_error=None):
        result = self.cli("record", arch, self.archives[arch], image_id or self.ids[arch],
                          *SCOPE, jar_digest)
        self.assert_result(result, expected_error)
        self.assertEqual(result.stdout, "")

    def assert_result(self, result, expected_error):
        if expected_error:
            self.assertEqual(result.returncode, 1, result)
            self.assertIn(expected_error, result.stderr)
        else:
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stderr, "")

    def record_both(self):
        for arch in self.archives:
            self.record(arch)

    def receipt(self, arch):
        return self.archives[arch].with_name("receipt.json")

    def edit_receipt(self, artifact_arch, **fields):
        path = self.receipt(artifact_arch)
        path.write_bytes(encode({**json.loads(path.read_bytes()), **fields}))

    def refresh_archive_digest(self, arch):
        # Preserve the receipt's archive digest binding so deeper validation runs.
        self.edit_receipt(arch, archive_digest=sha(self.archives[arch].read_bytes()))

    def merge(self, expected_error=None, *, scope=SCOPE):
        result = self.cli("merge", self.artifacts, *scope, self.layout)
        self.assert_result(result, expected_error)
        if expected_error:
            self.assertEqual(result.stdout, "")
            self.assertFalse(self.layout.exists())
            return None
        self.assertRegex(result.stdout, r"\Asha256:[0-9a-f]{64}\n\Z")
        return result.stdout.strip()

    def assert_layout(self, expected):
        index_digest = self.merge()
        self.assertEqual(json.loads((self.layout / "oci-layout").read_bytes()),
                         {"imageLayoutVersion": "1.0.0"})
        root = json.loads((self.layout / "index.json").read_bytes())
        data = (self.layout / blob(index_digest)).read_bytes()
        self.assertEqual(index_digest, sha(data))
        self.assertEqual(root, {"schemaVersion": 2, "mediaType": INDEX, "manifests": [{
            "mediaType": INDEX, "digest": index_digest, "size": len(data),
            "annotations": {REF: "release"},
        }]})
        descriptors = []
        expected_blobs = {blob(index_digest)}
        for arch in ("amd64", "arm64"):
            members = expected[arch]
            entry, = json.loads(members["index.json"])["manifests"]
            descriptors.append({key: entry[key] for key in ("mediaType", "size", "digest", "platform")})
            for path, contents in members.items():
                if path.startswith("blobs/sha256/"):
                    self.assertEqual((self.layout / path).read_bytes(), contents, path)
                    expected_blobs.add(path)
        self.assertEqual(json.loads(data), {"schemaVersion": 2, "mediaType": INDEX,
                                            "manifests": descriptors})
        self.assertEqual({str(path.relative_to(self.layout)) for path in
                          (self.layout / "blobs/sha256").iterdir()}, expected_blobs)

    def test_valid_layout_preserves_blobs_and_release_index(self):
        self.record_both()
        self.assert_layout(self.members)

    @unittest.skipUnless(os.getenv("BUILDX_ARCHIVE"), "no actual Buildx tar supplied")
    def test_actual_buildx_docker_exporter_archive(self):
        self.assertTrue(os.getenv("BUILDX_IMAGE_ID"), "supply the measured runtime image ID")
        path = self.archives["amd64"]
        shutil.copyfile(os.environ["BUILDX_ARCHIVE"], path)
        self.ids["amd64"] = os.environ["BUILDX_IMAGE_ID"]
        with tarfile.open(path, "r:") as archive:
            self.members["amd64"] = {m.name: archive.extractfile(m).read()
                                     for m in archive if m.isfile()}
        self.record_both()
        self.assert_layout(self.members)

    @unittest.skipUnless(os.getenv("BUILDX_OCI_ONLY_ARCHIVE"), "no actual OCI-only tar supplied")
    def test_actual_buildx_oci_only_archive_rejected(self):
        path = self.archives["amd64"]
        shutil.copyfile(os.environ["BUILDX_OCI_ONLY_ARCHIVE"], path)
        with tarfile.open(path, "r:") as archive:
            entry, = json.load(archive.extractfile("index.json"))["manifests"]
            image_id = json.load(archive.extractfile(blob(entry["digest"])))["config"]["digest"]
        self.record("amd64", image_id=image_id, expected_error="missing tar member 'manifest.json'")
        self.assertFalse(self.receipt("amd64").exists())

    def test_wrong_arch_and_config_platform(self):
        shutil.copyfile(self.archives["arm64"], self.archives["amd64"])
        self.record("amd64", image_id=self.ids["arm64"], expected_error="index platform: expected linux/amd64")
        members, image_id = image_fixture("amd64", config_arch="arm64")
        write_tar(self.archives["amd64"], members)
        self.record("amd64", image_id=image_id, expected_error="image config: expected linux/amd64")
        self.assertFalse(self.receipt("amd64").exists())

    def test_duplicate_arch_in_second_artifact(self):
        self.record_both()
        shutil.copyfile(self.archives["amd64"], self.archives["arm64"])
        self.edit_receipt("arm64", image_id=self.ids["amd64"])
        self.refresh_archive_digest("arm64")
        self.merge("arm64: index platform: expected linux/arm64")

    def test_wrong_runtime_image_id(self):
        self.record("amd64", image_id=self.ids["arm64"], expected_error="runtime image ID does not match")
        self.assertFalse(self.receipt("amd64").exists())
        self.record_both()
        self.edit_receipt("amd64", image_id=self.ids["arm64"])
        self.merge("runtime image ID does not match")

    def test_jar_digests_must_be_valid_and_match(self):
        self.record("amd64", jar_digest=JAR_DIGEST[7:], expected_error="runtime JAR digest must be")
        self.assertFalse(self.receipt("amd64").exists())
        self.record("amd64")
        different_jar = sha(b"different offline fixture JAR")
        self.record("arm64", jar_digest=different_jar)
        self.assertEqual(json.loads(self.receipt("arm64").read_bytes())["jar_digest"], different_jar)
        self.merge("native images have different JAR digests")
        self.edit_receipt("arm64", jar_digest=different_jar.upper())
        self.merge("arm64: receipt.json: invalid jar_digest")

    def test_scope_requires_exact_release_commit_run_and_attempt(self):
        self.record_both()
        for i, key in enumerate(("release", "commit", "run_id", "run_attempt")):
            with self.subTest(key=key):
                expected = list(SCOPE)
                expected[i] += "0"
                self.merge(f"{key} mismatch", scope=expected)
        self.edit_receipt("arm64", arch="amd64")
        self.merge("arm64: receipt.json: arch mismatch")

    def test_missing_archive_or_receipt(self):
        self.record_both()
        self.archives["arm64"].unlink()
        self.merge("arm64: [Errno 2]")
        self.receipt("arm64").unlink()
        self.merge("receipt.json")

    def test_archive_digest_must_match_receipt(self):
        self.record_both()
        with self.archives["arm64"].open("ab") as archive:
            archive.write(b"\x00")
        self.merge("archive digest does not match receipt")

    def test_missing_or_corrupt_shared_blob_even_when_other_archive_has_it(self):
        self.record_both()
        members = self.members["arm64"]
        path = json.loads(members["manifest.json"])[0]["Layers"][0]
        data = members.pop(path)
        write_tar(self.archives["arm64"], members)
        self.refresh_archive_digest("arm64")
        self.merge("missing tar member")
        members[path] = data[:-1] + bytes([data[-1] ^ 1])
        write_tar(self.archives["arm64"], members)
        self.refresh_archive_digest("arm64")
        self.merge("blob digest/size mismatch")

    def test_bad_blob_descriptor_media_type_or_size(self):
        for options, error in (({"layer_type": "application/vnd.docker.image.rootfs.diff.tar.gzip"},
                                "invalid OCI media type"),
                               ({"size_delta": 1}, "blob size mismatch")):
            with self.subTest(options=options):
                members, image_id = image_fixture("amd64", **options)
                write_tar(self.archives["amd64"], members)
                self.record("amd64", image_id=image_id, expected_error=error)

    def test_bad_docker_manifest_mapping(self):
        self.record_both()
        members = self.members["amd64"]
        image, = json.loads(members["manifest.json"])
        for legacy, error in (
            ([{**image, "Layers": image["Layers"][::-1]}], "Layers do not match ordered OCI layer paths"),
            ([{**image, "Config": "./" + image["Config"]}], "Config does not match OCI image config path"),
            ([{**image, "config": "elsewhere"}], "unexpected fields"),
            ([image, image], "expected exactly one image"),
        ):
            with self.subTest(error=error):
                members["manifest.json"] = encode(legacy)
                write_tar(self.archives["amd64"], members)
                self.refresh_archive_digest("amd64")
                self.merge(f"Docker manifest.json: {error}")

    def test_docker_manifest_is_required(self):
        members = self.members["amd64"]
        del members["manifest.json"]
        write_tar(self.archives["amd64"], members)
        self.record("amd64", expected_error="missing tar member 'manifest.json'")

    def test_path_traversal_links_and_duplicate_members_rejected(self):
        members = self.members["amd64"]
        traversal = tarfile.TarInfo("../../outside")
        digest_path = blob(self.ids["amd64"])
        link = tarfile.TarInfo(digest_path)
        link.type = tarfile.SYMTYPE
        link.linkname = "/etc/passwd"
        for content, extra, error in ((members, traversal, "unexpected tar member"),
                                      (members, "manifest.json", "duplicate tar member"),
                                      ({k: v for k, v in members.items() if k != digest_path},
                                       link, "expected regular tar member")):
            with self.subTest(error=error):
                write_tar(self.archives["amd64"], content, extra=(extra,))
                self.record("amd64", expected_error=error)


if __name__ == "__main__":
    unittest.main()
