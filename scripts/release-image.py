#!/usr/bin/env python3
"""Bind load-tested Buildx archives to their run and merge the two native images.

Use the docker-container builder's explicit type=docker,oci-mediatypes=true,dest=...
exporter with provenance and SBOM disabled. OCI-only tars are not accepted: the
legacy manifest.json is required to match what Docker loaded to the OCI blobs.
"""

import argparse
import hashlib
import json
from pathlib import Path
import re
import sys
import tarfile
import tempfile


ARCHES = ("amd64", "arm64")
INDEX = "application/vnd.oci.image.index.v1+json"
MANIFEST = "application/vnd.oci.image.manifest.v1+json"
CONFIG = "application/vnd.oci.image.config.v1+json"
LAYERS = {"application/vnd.oci.image.layer.v1.tar" + suffix
          for suffix in ("", "+gzip", "+zstd")}
LAYOUT_VERSION = {"imageLayoutVersion": "1.0.0"}
REF = "org.opencontainers.image.ref.name"
SHA256 = re.compile(r"sha256:[0-9a-f]{64}")
BLOB_PATH = re.compile(r"blobs/sha256/[0-9a-f]{64}")
JSON_MEMBERS = {"oci-layout", "index.json", "manifest.json"}
JSON_LIMIT = 16 * 1024 * 1024


def require(condition, message):
    if not condition:
        raise ValueError(message)


def is_digest(value):
    return isinstance(value, str) and SHA256.fullmatch(value) is not None


def blob_path(value):
    # Only validated SHA-256 digests reach here; archive names never become paths.
    return "blobs/sha256/" + value[7:]


def digest(data):
    return "sha256:" + hashlib.sha256(data).hexdigest()


def hash_stream(source, target=None):
    sha = hashlib.sha256()
    size = 0
    for chunk in iter(lambda: source.read(1024 * 1024), b""):
        sha.update(chunk)
        size += len(chunk)
        if target is not None:
            target.write(chunk)
    return "sha256:" + sha.hexdigest(), size


def unique_object(pairs):
    obj = {}
    for key, value in pairs:
        require(key not in obj, f"duplicate JSON key {key!r}")
        obj[key] = value
    return obj


def invalid_constant(value):
    raise ValueError(f"invalid JSON constant {value}")


def read_json(source, name):
    try:
        data = source.read(JSON_LIMIT + 1)
        require(len(data) <= JSON_LIMIT, "JSON metadata too large")
        return data, json.loads(data.decode("utf-8"), object_pairs_hook=unique_object,
                                parse_constant=invalid_constant)
    except (ValueError, RecursionError) as exc:
        raise ValueError(f"{name}: {exc}") from exc


def json_bytes(value):
    return json.dumps(value, separators=(",", ":"), sort_keys=True).encode("utf-8")


def object_value(value, name):
    require(isinstance(value, dict), f"{name}: expected an object")
    return value


def single_entry(value, name):
    require(isinstance(value, list) and len(value) == 1,
            f"{name}: expected exactly one image")
    return object_value(value[0], name)


def document(value, media_type, name):
    obj = object_value(value, name)
    require(type(obj.get("schemaVersion")) is int and obj["schemaVersion"] == 2
            and obj.get("mediaType") == media_type, f"{name}: expected OCI {media_type}")
    return obj


class BuildxArchive:
    """Read only the known members of an OCI-enabled Docker exporter tar."""

    def __init__(self, tar):
        self.tar = tar
        self.members = {}
        for member in tar:
            name = member.name
            require(name not in self.members, f"duplicate tar member {name!r}")
            if name in {"blobs", "blobs/sha256"}:
                require(member.isdir(), f"expected tar directory {name!r}")
            else:
                require(name in JSON_MEMBERS or BLOB_PATH.fullmatch(name),
                        f"unexpected tar member {name!r}")
                require(member.type in (tarfile.REGTYPE, tarfile.AREGTYPE)
                        and not member.issparse(), f"expected regular tar member {name!r}")
            self.members[name] = member

    def member(self, name):
        require(name in self.members, f"missing tar member {name!r}")
        return self.members[name]

    def metadata(self, name):
        with self.tar.extractfile(self.member(name)) as source:
            return read_json(source, name)[1]

    def blob_member(self, descriptor):
        member = self.member(blob_path(descriptor["digest"]))
        require(member.size == descriptor["size"], f"{member.name}: blob size mismatch")
        return member

    def descriptor(self, value, media_types, name):
        obj = object_value(value, name)
        media_type, sha, size = (obj.get(key) for key in ("mediaType", "digest", "size"))
        require(isinstance(media_type, str) and media_type in media_types,
                f"{name}: invalid OCI media type")
        require(is_digest(sha), f"{name}: invalid SHA-256 digest")
        require(type(size) is int and size >= 0, f"{name}: invalid blob size")
        self.blob_member(obj)
        return obj

    def blob_json(self, descriptor):
        member = self.blob_member(descriptor)
        with self.tar.extractfile(member) as source:
            data, value = read_json(source, member.name)
        require((digest(data), len(data)) == (descriptor["digest"], descriptor["size"]),
                f"{member.name}: blob digest/size mismatch")
        return value

    def copy_blob(self, descriptor, layout):
        member = self.blob_member(descriptor)
        target = layout / blob_path(descriptor["digest"])
        with self.tar.extractfile(member) as source:
            if target.exists():
                # A shared layer still has to match in each input archive.
                observed = hash_stream(source)
            else:
                with target.open("xb") as output:
                    observed = hash_stream(source, output)
        require(observed == (descriptor["digest"], descriptor["size"]),
                f"{member.name}: blob digest/size mismatch")

    def image(self, arch, image_id, layout=None):
        require(self.metadata("oci-layout") == LAYOUT_VERSION, "unsupported OCI layout version")
        index = document(self.metadata("index.json"), INDEX, "index.json")
        entry = self.descriptor(single_entry(index.get("manifests"), "index.json"),
                                {MANIFEST}, "image manifest descriptor")
        platform = object_value(entry.get("platform"), "index platform")
        check_platform(platform, arch, "index platform")

        manifest = document(self.blob_json(entry), MANIFEST, "image manifest")
        require("subject" not in manifest and "artifactType" not in manifest,
                "image manifest: unexpected OCI artifact fields")
        config = self.descriptor(manifest.get("config"), {CONFIG}, "image config descriptor")
        require(config["digest"] == image_id, "runtime image ID does not match OCI config digest")
        config_doc = object_value(self.blob_json(config), "image config")
        check_platform(config_doc, arch, "image config")
        require(isinstance(manifest.get("layers"), list), "image manifest: expected layers array")
        layers = [self.descriptor(layer, LAYERS, f"layer {i}")
                  for i, layer in enumerate(manifest["layers"])]

        legacy = single_entry(self.metadata("manifest.json"), "Docker manifest.json")
        # Docker's JSON parser can also match fields case-insensitively. Only
        # allow the exact exporter keys so it cannot read a second mapping.
        require(legacy.keys() <= {"Config", "Layers", "RepoTags"},
                "Docker manifest.json: unexpected fields")
        require(legacy.get("Config") == blob_path(config["digest"]),
                "Docker manifest.json: Config does not match OCI image config path")
        require(legacy.get("Layers") == [blob_path(layer["digest"]) for layer in layers],
                "Docker manifest.json: Layers do not match ordered OCI layer paths")

        if layout is not None:
            for descriptor in (entry, config, *layers):
                self.copy_blob(descriptor, layout)

        # Do not propagate the build archive's temporary image tag/annotations.
        result = {key: entry[key] for key in ("mediaType", "digest", "size")}
        result["platform"] = {key: platform[key] for key in ("os", "architecture", "variant")
                              if key in platform}
        return result


def check_platform(value, arch, name):
    require(value.get("os") == "linux" and value.get("architecture") == arch,
            f"{name}: expected linux/{arch}, got {value.get('os')!r}/{value.get('architecture')!r}")
    if "variant" in value:
        require(value["variant"] == {"amd64": "v1", "arm64": "v8"}[arch],
                f"{name}: unexpected linux/{arch} variant {value['variant']!r}")


def scope(args):
    result = {key: getattr(args, key) for key in ("release", "commit", "run_id", "run_attempt")}
    require(all(result.values()), "release, commit, run ID, and run attempt must be nonempty")
    return result


def record(args):
    receipt = {**scope(args), "version": 1, "arch": args.arch, "image_id": args.image_id,
               "jar_digest": args.jar_digest}
    require(is_digest(args.image_id), "runtime image ID must be a sha256 digest")
    require(is_digest(args.jar_digest), "runtime JAR digest must be a sha256 digest")
    output = args.archive.with_name("receipt.json")
    require(args.archive != output, "archive must not be named receipt.json")
    with args.archive.open("rb") as source:
        with tarfile.open(fileobj=source, mode="r:") as tar:
            BuildxArchive(tar).image(args.arch, args.image_id)
        source.seek(0)
        receipt["archive_digest"] = hash_stream(source)[0]
    with tempfile.TemporaryDirectory(dir=output.parent, prefix=".release-receipt-") as temp:
        pending = Path(temp) / "receipt.json"
        pending.write_bytes(json_bytes(receipt) + b"\n")
        pending.replace(output)


def read_receipt(path, arch, expected):
    try:
        with (path / "receipt.json").open("rb") as source:
            receipt = object_value(read_json(source, "receipt.json")[1], "receipt.json")
        require(type(receipt.get("version")) is int and receipt["version"] == 1,
                "receipt.json: unsupported version")
        for key, value in {**expected, "arch": arch}.items():
            require(receipt.get(key) == value, f"receipt.json: {key} mismatch")
        for key in ("image_id", "archive_digest", "jar_digest"):
            require(is_digest(receipt.get(key)), f"receipt.json: invalid {key}")
        return receipt
    except (ValueError, OSError) as exc:
        raise ValueError(f"{arch}: {exc}") from exc


def merge_image(path, arch, receipt, layout):
    try:
        with (path / "image.tar").open("rb") as source:
            require(hash_stream(source)[0] == receipt["archive_digest"],
                    "image.tar: archive digest does not match receipt")
            source.seek(0)
            with tarfile.open(fileobj=source, mode="r:") as tar:
                return BuildxArchive(tar).image(arch, receipt["image_id"], layout)
    except (ValueError, OSError, tarfile.TarError, EOFError) as exc:
        raise ValueError(f"{arch}: {exc}") from exc


def merge(args):
    expected = scope(args)
    require(not (args.layout.exists() or args.layout.is_symlink()), "output layout already exists")
    receipts = {arch: read_receipt(args.directory / arch, arch, expected) for arch in ARCHES}
    require(len({receipt["jar_digest"] for receipt in receipts.values()}) == 1,
            "native images have different JAR digests")
    with tempfile.TemporaryDirectory(dir=args.layout.parent, prefix=".release-image-") as temp:
        layout = Path(temp) / "layout"
        (layout / "blobs/sha256").mkdir(parents=True)
        manifests = [merge_image(args.directory / arch, arch, receipts[arch], layout)
                     for arch in ARCHES]
        index = json_bytes({"schemaVersion": 2, "mediaType": INDEX, "manifests": manifests})
        index_digest = digest(index)
        (layout / blob_path(index_digest)).write_bytes(index)
        (layout / "oci-layout").write_bytes(json_bytes(LAYOUT_VERSION))
        (layout / "index.json").write_bytes(json_bytes({
            "schemaVersion": 2, "mediaType": INDEX, "manifests": [{
                "mediaType": INDEX, "digest": index_digest, "size": len(index),
                "annotations": {REF: "release"},
            }],
        }))
        layout.rename(args.layout)
    print(index_digest)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    record_parser = commands.add_parser("record", help="write receipt.json beside the tested tar")
    record_parser.add_argument("arch", choices=ARCHES)
    record_parser.add_argument("archive", type=Path)
    record_parser.add_argument("image_id", help="SHA-256 image ID observed after docker load")
    merge_parser = commands.add_parser("merge", help="assemble the OCI layout tagged release")
    merge_parser.add_argument("directory", type=Path)
    for command in (record_parser, merge_parser):
        for key in ("release", "commit", "run_id", "run_attempt"):
            command.add_argument(key)
    record_parser.add_argument("jar_digest", help="SHA-256 digest of the JAR in the loaded container")
    merge_parser.add_argument("layout", type=Path, help="new layout path (parent must exist)")
    args = parser.parse_args()
    try:
        (record if args.command == "record" else merge)(args)
    except (ValueError, OSError, tarfile.TarError, EOFError) as exc:
        parser.exit(1, f"release-image: {exc}\n")


if __name__ == "__main__":
    main()
