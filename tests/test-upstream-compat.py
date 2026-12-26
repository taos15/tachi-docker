#!/usr/bin/env python3
"""Offline tests for upstream inventory parsing and the comparator exit policy."""

import copy
import io
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from zipfile import ZipFile


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/upstream-compat.py"
COMPAT = runpy.run_path(str(SCRIPT))
BASELINE = COMPAT["BASELINE"]
TAG = "v9.8.765"
SHA = "0123456789abcdef0123456789abcdef01234567"
CLASS = "suwayomi/tachidesk/MainKt.class"
README = """# About

| Variable | Default | Description |
|---|---|---|
| NOT_ENV_CONFIG | | unrelated table |

# Environment Variables

Example only: FAKE_FILE=/not/a/setting

| Variable | Server Default | Description |
|:---------|---------------:|:------------|
| **BIND_PORT** | `4567` | Mentions `NOT_A_SETTING` or A_B |
| `AUTH_PASSWORD` | ` ` | A real setting |
| `AUTH_MODE` | `none` | Replaces the deprecated `BASIC_AUTH_ENABLED` |
| `OLD_SETTING` | `false` | Deprecated; see NEW_SETTING |
| `OLDER_SETTING` | `false` | `OLDER_SETTING` is no longer supported |
"""
STARTUP = r'''#!/bin/sh
# sed -i -r "s/server.no = true/server.no = ${COMMENTED:-\1} #/" server.conf
echo "Mention ${MENTION_ONLY} ${FAKE_FILE}"  # not a mapping
[ -f "${FAKE_FILE}" ] && echo "Mention ${NOT_AN_ENV_SETTING}"
export TZ="${TZ:-Etc/UTC}"
export AUTH_PASSWORD=$(cat "${AUTH_PASSWORD_FILE}")
export BASIC_AUTH_PASSWORD="$(cat -- "$BASIC_AUTH_PASSWORD_FILE")" # shell comment
AUTH_PASSWORD_VAL="${AUTH_PASSWORD:-${BASIC_AUTH_PASSWORD}}"
sed -i -r "s/server.port = ([0-9]+)/server.port = ${BIND_PORT:-\1} #/" server.conf
sed -i -r "s|server.authPassword = .*|server.authPassword = \"${AUTH_PASSWORD_VAL:-\1}\" #|" server.conf
sed -i -r "s/server.basicAuthPassword = .*/server.basicAuthPassword = ${BASIC_AUTH_PASSWORD:-\1} #/" server.conf
sed -i -r "s/server.systemTrayEnabled = .*/server.systemTrayEnabled = false #/" server.conf
sed -i -r "s/server.fromPattern = ${NOT_A_SETTING}/server.fromPattern = false #/" server.conf
sed -i -r "s/server.notHere = .*/server.notHere = ${NOT_A_SETTING}/" not-server.conf
sed -i -r 's/server.singleQuoted = .*/server.singleQuoted = ${LITERAL_ONLY}/' server.conf
sed -i -r "s/server.previousKey = .*/server.newKey = true #/" server.conf
perl -0777 -i -pe 's/server\.extensionStores = (\[.*?\])/server.extensionStores = $ENV{EXTENSION_STORES}/gs' server.conf
'''
DOCKERFILE = r'''FROM eclipse-temurin:25-jdk AS builder
RUN apt-get -y install gcc
FROM --platform=$TARGETPLATFORM eclipse-temurin:25-jre-noble
ARG TACHIDESK_KCEF=y # y or n, empty for auto-detection
RUN apt-get update && apt-get -y install -y curl tini && rm -rf /tmp/cache
RUN if [ "$TACHIDESK_KCEF" = "y" ]; then \
      apt-get -y install --no-install-recommends xvfb \
        libegl1 && apt-get clean; \
    fi
RUN echo 'apt-get install fake'
# RUN apt-get install unused
'''
REFERENCE = '''# server.notActual = true
server.port = 4567 # default: 4567
server.authPassword = "quoted # value, even // in a string" // comment
server.precision = 0.0
server.authMode = NONE # default: NONE ; options: NONE, BASIC_AUTH
server.extensionStores = [
  "https://example.test/#foo", "a,b"
]
server.downloadConversions = {
  "image/webp" = { quality = 0.8 }
}
server.unresolved = ${?UNRESOLVED}
server.optional = null,
'''


class OfflineCheck(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.work = Path(self.temp.name)

    def run_script(self, *args):
        return subprocess.run([sys.executable, SCRIPT, *args], text=True, capture_output=True, check=False)

    def fixture_jar(self, config=REFERENCE, tag=TAG):
        path = self.work / "preview.jar"
        with ZipFile(path, "w") as jar:
            jar.writestr("META-INF/MANIFEST.MF", f"Manifest-Version: 1.0\r\nMain-Class: suwayomi.tachidesk.\r\n"
                         f" MainKt\r\nSpecification-Version: {tag}\r\nX-JBR-Release: jbr-release-25-test\r\n")
            jar.writestr(CLASS, b"\xca\xfe\xba\xbe\x00\x00\x00\x41")
            jar.writestr("suwayomi/Other.class", b"\xca\xfe\xba\xbe\xff\xff\x00\x45")
            jar.writestr("other/Library.class", b"\xca\xfe\xba\xbe\x00\x00\xff\xff")
            jar.writestr("META-INF/versions/25/suwayomi/Other.class", b"\xca\xfe\xba\xbe\x00\x00\xff\xff")
            jar.writestr("server-reference.conf", config)
        return path

    def docker_fixture(self):
        marker = self.work / "must-not-create"
        files = {"README.md": README, "Dockerfile": DOCKERFILE,
                 "scripts/startup_script.sh": STARTUP + f'\ntouch "{marker}"\n'}
        for name, source in files.items():
            path = self.work / name
            path.parent.mkdir(exist_ok=True)
            path.write_text(source, encoding="utf-8")
        return files, marker

    def test_offline_snapshot_parses_data_not_mentions(self):
        _, marker = self.docker_fixture()
        result = self.run_script("snapshot", "--docker-dir", self.work, "--docker-sha", SHA,
                                 "--tag", TAG, "--jar", self.fixture_jar())
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(marker.exists())
        data = json.loads(result.stdout)["inventory"]
        self.assertEqual(set(data["docs"]), {"BIND_PORT", "AUTH_PASSWORD", "AUTH_MODE", "OLD_SETTING", "OLDER_SETTING"})
        self.assertEqual(data["docs_deprecated"], {"OLD_SETTING": True, "OLDER_SETTING": True})
        self.assertEqual(data["mappings"], {"AUTH_PASSWORD": ["server.authPassword"],
                                           "BASIC_AUTH_PASSWORD": ["server.authPassword", "server.basicAuthPassword"],
                                           "BIND_PORT": ["server.port"], "EXTENSION_STORES": ["server.extensionStores"]})
        self.assertEqual(data["aliases"], {"BASIC_AUTH_PASSWORD": ["AUTH_PASSWORD", "${BASIC_AUTH_PASSWORD}"]})
        self.assertEqual(data["files"], {"AUTH_PASSWORD_FILE": "AUTH_PASSWORD",
                                        "BASIC_AUTH_PASSWORD_FILE": "BASIC_AUTH_PASSWORD"})
        self.assertEqual(data["env_defaults"], {"TZ": "Etc/UTC"})
        self.assertEqual(data["startup_defaults"], {"server.systemTrayEnabled": "false", "server.fromPattern": "false",
                                                    "server.singleQuoted": "${LITERAL_ONLY}", "server.newKey": "true"})
        self.assertEqual(data["startup_rewrites"], {"server.previousKey": ["server.newKey"]})
        self.assertEqual(data["sed_fallbacks"]["server.port"], [r"${BIND_PORT:-\1}"])
        self.assertEqual(data["runtime"], {"always_packages": ["curl", "tini"],
                                          "conditional_packages": ["libegl1", "xvfb"],
                                          "image": "eclipse-temurin:25-jre-noble", "app_class_java": 25,
                                          "app_preview_bytecode": True, "manifest_jbr_release": "jbr-release-25-test",
                                          "tachidesk_kcef_arg_default": "y"})
        self.assertEqual({key: value[0] for key, value in data["reference"].items()},
                         {"server.port": "int", "server.authPassword": "string", "server.precision": "decimal",
                          "server.authMode": "string", "server.extensionStores": "array",
                          "server.downloadConversions": "object", "server.unresolved": "unknown", "server.optional": "null"})
        self.assertEqual(data["reference"]["server.authPassword"][1], '"quoted # value, even // in a string"')
        self.assertEqual(data["options"], {"server.authMode": ["BASIC_AUTH", "NONE"]})

    def test_baseline_clean_and_informational_docs_default_edit(self):
        result = self.run_script("check", BASELINE)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        for known in ("legacy alias", "SYNCYOMI_API_KEY", "HIKARI_MAX_POOL_SIZE"):
            self.assertIn(known, result.stdout)
        edited = json.loads(BASELINE.read_text(encoding="utf-8"))
        edited["inventory"]["docs"]["HIKARI_MAX_POOL_SIZE"] = "6"
        result = self.check_document(edited)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertIn("INFO: docs: changed HIKARI_MAX_POOL_SIZE", result.stdout)

    def check_document(self, document):
        entry = self.work / "candidate.json"
        entry.write_text(json.dumps(document), encoding="utf-8")
        return self.run_script("check", entry)

    def test_raw_semantic_changes_with_unchanged_mappings_and_packages(self):
        files, _ = self.docker_fixture()
        jar = self.fixture_jar()
        before = COMPAT["inventory"](files, SHA, jar, TAG)
        rows = COMPAT["read_environment"]()
        original_issues, _ = COMPAT["compare"](before, before, rows)
        cases = (
            ("scripts/startup_script.sh", r"${BIND_PORT:-\1}", "${BIND_PORT:-8080}",
             "sed fallbacks: changed server.port"),
            ("Dockerfile", "ARG TACHIDESK_KCEF=y", "ARG TACHIDESK_KCEF=n",
             'runtime: changed tachidesk_kcef_arg_default: "y" -> "n"'),
        )
        for path, old, new, expected in cases:
            with self.subTest(path=path):
                edited = {**files, path: files[path].replace(old, new)}
                candidate = COMPAT["inventory"](edited, SHA, jar, TAG)
                self.assertEqual(candidate["inventory"]["mappings"], before["inventory"]["mappings"])
                for mode in ("always_packages", "conditional_packages"):
                    self.assertEqual(candidate["inventory"]["runtime"][mode], before["inventory"]["runtime"][mode])
                issues, _ = COMPAT["compare"](candidate, before, rows)
                changes = set(issues) - set(original_issues)
                self.assertEqual(len(changes), 1, changes)
                self.assertIn(expected, changes.pop())

    def test_actionable_changes(self):
        sample = json.loads(BASELINE.read_text(encoding="utf-8"))
        cases = {
            "docs: added NOVEL_OPTION": lambda data: data["docs"].update(NOVEL_OPTION="true"),
            "docs: removed WEB_UI_ENABLED": lambda data: data["docs"].pop("WEB_UI_ENABLED"),
            "possible variable rename: BIND_PORT -> HTTP_PORT": lambda data: data["mappings"].update(
                HTTP_PORT=data["mappings"].pop("BIND_PORT")),
            "mappings: changed BIND_PORT": lambda data: data["mappings"].update(BIND_PORT=["server.httpPort"]),
            "startup rewrites: added server.oldPort": lambda data: data["startup_rewrites"].update(
                {"server.oldPort": ["server.port"]}),
            "docs deprecated: added BIND_PORT": lambda data: data["docs_deprecated"].update(BIND_PORT=True),
            "files: removed AUTH_PASSWORD_FILE": lambda data: data["files"].pop("AUTH_PASSWORD_FILE"),
            "aliases: changed BASIC_AUTH_ENABLED": lambda data: data["aliases"]["BASIC_AUTH_ENABLED"].append("changed"),
            "environment.tsv type int disagrees with server.port reference type bool": lambda data: data["reference"].update(
                {"server.port": ["bool", "false"]}),
            "reference: added server.newSettings": lambda data: data["reference"].update({"server.newSettings": ["array", "[ ]"]}),
            "reference: removed server.port": lambda data: data["reference"].pop("server.port"),
            "reference enum options differ from environment.tsv": lambda data: data["options"]["server.authMode"].pop(),
            "runtime: changed app_class_java": lambda data: data["runtime"].update(app_class_java=28),
            "runtime: changed image": lambda data: data["runtime"].update(image="openjdk:27"),
            'added ["libnew"]': lambda data: data["runtime"]["conditional_packages"].append("libnew"),
        }
        for expected, mutate in cases.items():
            with self.subTest(expected=expected):
                candidate = copy.deepcopy(sample)
                mutate(candidate["inventory"])
                result = self.check_document(candidate)
                self.assertEqual(result.returncode, 1, result.stderr + result.stdout)
                self.assertIn(expected, result.stdout)

    def test_bad_format_and_wrong_jar_are_tooling_failures(self):
        self.docker_fixture()
        for tag, config, message in (("not-the-tag", REFERENCE, "does not match exact tag"),
                                     (TAG, 'include url("https://invalid.test")', "expected dotted assignment")):
            with self.subTest(message=message):
                result = self.run_script("snapshot", "--docker-dir", self.work, "--docker-sha", SHA,
                                         "--tag", TAG, "--jar", self.fixture_jar(config, tag))
                self.assertEqual(result.returncode, 2, result.stderr + result.stdout)
                self.assertIn(message, result.stderr)
        result = self.check_document({})
        self.assertEqual(result.returncode, 2, result.stderr + result.stdout)
        self.assertNotIn("DRIFT:", result.stdout)

    def test_live_discovery_pins_docker_and_reuses_exact_jar(self):
        files, marker = self.docker_fixture()
        discover = COMPAT["discover"]
        mocked = Mock(side_effect=[json.dumps([{"sha": SHA}]), *(files[name] for name in COMPAT["DOCKER_FILES"])])
        with patch.dict(discover.__globals__, fetch=mocked):
            data = discover(self.fixture_jar(), TAG)
        self.assertEqual(data["docker_sha"], SHA)
        self.assertEqual(data["preview_tag"], TAG)
        self.assertFalse(marker.exists())
        self.assertEqual(mocked.call_count, 4)
        self.assertEqual(mocked.call_args_list[0].kwargs, {"api": True})
        for call, name in zip(mocked.call_args_list[1:], COMPAT["DOCKER_FILES"]):
            self.assertEqual(call.args, (f"https://raw.githubusercontent.com/{COMPAT['DOCKER_REPO']}/{SHA}/{name}",))

    def test_api_token_uses_stdin_and_timeout_does_not_disclose_argv(self):
        token = "synthetic-token-not-for-logs"
        timeout = subprocess.TimeoutExpired(["curl", f"Authorization: Bearer {token}", "untrusted-argv"], 75)
        stderr = io.StringIO()
        with (patch.dict(os.environ, GH_TOKEN=token),
              patch.object(subprocess, "run", side_effect=timeout) as run,
              patch.object(sys, "argv", [str(SCRIPT), "live", "--tag", TAG]),
              patch.object(sys, "stderr", stderr)):
            self.assertEqual(COMPAT["main"](), 2)
        run.assert_called_once()
        argv = run.call_args.args[0]
        header = argv.index("--header")
        self.assertEqual(argv[header + 1], "@-")
        self.assertNotIn(token, " ".join(argv))
        self.assertIn(f"Authorization: Bearer {token}\n".encode(), run.call_args.kwargs["input"])
        self.assertEqual(stderr.getvalue(), "Upstream compatibility source/tooling failure: subprocess timed out\n")

    def test_api_rejects_header_delimiters_before_invoking_curl(self):
        for delimiter in ("\r", "\n"):
            with (self.subTest(delimiter=delimiter),
                  patch.dict(os.environ, GH_TOKEN=f"synthetic-token{delimiter}Injected: header"),
                  patch.object(subprocess, "run") as run,
                  self.assertRaisesRegex(COMPAT["SourceError"], "^invalid GitHub API authorization header$")):
                COMPAT["fetch"]("https://api.github.com/", api=True)
            run.assert_not_called()


if __name__ == "__main__":
    unittest.main()
