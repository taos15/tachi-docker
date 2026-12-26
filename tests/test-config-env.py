#!/usr/bin/env python3
"""Run the configuration helper against a local, installed Suwayomi JAR.

From the repository root: python3 tests/test-config-env.py /path/to/Suwayomi-Server.jar
Or set SUWAYOMI_JAR. Use --java to pick a JDK with Java source-file support.
The fixture is offline; LinuxServer's TZ and FILE__ handling need a container test.
"""

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
from threading import Thread
import unittest
import zipfile


APP = Path(__file__).resolve().parents[1] / "root/app/suwayomi-server"
MAP = APP / "environment.tsv"
SECRET = 'cp3-secret-direct: "雪" / \\ & $ ${literal}\t\nsecond line'
FILE_SECRET = 'cp3-secret-file: "é" / \\ & $\nsecond line  '
LEGACY_SECRET = "cp3-secret-legacy"
CONVERSIONS = '''{
  # Real HOCON, not just JSON
  "image/webp" = {
    target = "image/jpeg"
    compressionLevel = 0.75
  }
  default = {
    target = "https://convert.invalid/api?key=x&format=png"
    callTimeout = "12s"
    connectTimeout = "3s"
    headers = { "X-Example" = "a&b" }
  }
}'''
STORES = '''[
  "https://one.invalid/index.min.json?ref=a&tag=b#fragment",
  "https://two.invalid/雪/index.min.json"
]'''

# Independent fixtures: name, HOCON path, environment input, expected typed value.
# Do not derive these paths or expected values from the runtime map or JAR defaults.
PRIMARY = [
    ("BIND_IP", "server.ip", "127.0.0.4", "127.0.0.4"),
    ("BIND_PORT", "server.port", "7654", 7654),
    ("SOCKS_PROXY_ENABLED", "server.socksProxyEnabled", "true", True),
    ("SOCKS_PROXY_VERSION", "server.socksProxyVersion", "4", 4),
    ("SOCKS_PROXY_HOST", "server.socksProxyHost", "proxy.invalid", "proxy.invalid"),
    ("SOCKS_PROXY_PORT", "server.socksProxyPort", "1088", "1088"),
    ("SOCKS_PROXY_USERNAME", "server.socksProxyUsername", "socks-fixture", "socks-fixture"),
    ("SOCKS_PROXY_PASSWORD", "server.socksProxyPassword", SECRET + "-socks", SECRET + "-socks"),
    ("AUTH_MODE", "server.authMode", "SIMPLE_LOGIN", "SIMPLE_LOGIN"),
    ("AUTH_USERNAME", "server.authUsername", "reader-雪", "reader-雪"),
    ("AUTH_PASSWORD", "server.authPassword", SECRET, SECRET),
    ("JWT_AUDIENCE", "server.jwtAudience", "test-interface", "test-interface"),
    ("JWT_TOKEN_EXPIRY", "server.jwtTokenExpiry", "7m", "7m"),
    ("JWT_REFRESH_EXPIRY", "server.jwtRefreshExpiry", "3d", "3d"),
    ("DEBUG", "server.debugLogsEnabled", "true", True),
    ("MAX_LOG_FILES", "server.maxLogFiles", "12", 12),
    ("MAX_LOG_FILE_SIZE", "server.maxLogFileSize", "15MB", "15MB"),
    ("MAX_LOG_FOLDER_SIZE", "server.maxLogFolderSize", "90mb", "90mb"),
    ("WEB_UI_ENABLED", "server.webUIEnabled", "false", False),
    ("WEB_UI_FLAVOR", "server.webUIFlavor", "VUI", "VUI"),
    ("WEB_UI_CHANNEL", "server.webUIChannel", "PREVIEW", "PREVIEW"),
    ("WEB_UI_UPDATE_INTERVAL", "server.webUIUpdateCheckInterval", "2.5", 2.5),
    ("DOWNLOAD_AS_CBZ", "server.downloadAsCbz", "true", True),
    ("DOWNLOAD_CONVERSIONS", "server.downloadConversions", CONVERSIONS, {
        "image/webp": {"target": "image/jpeg", "compressionLevel": 0.75},
        "default": {"target": "https://convert.invalid/api?key=x&format=png", "callTimeout": "12s",
                    "connectTimeout": "3s", "headers": {"X-Example": "a&b"}},
    }),
    ("EXTENSION_STORES", "server.extensionStores", STORES, [
        "https://one.invalid/index.min.json?ref=a&tag=b#fragment",
        "https://two.invalid/雪/index.min.json",
    ]),
    ("MAX_SOURCES_IN_PARALLEL", "server.maxSourcesInParallel", "9", 9),
    ("UPDATE_INTERVAL", "server.globalUpdateInterval", "7.25", 7.25),
    ("BACKUP_TIME", "server.backupTime", "23:59", "23:59"),
    ("BACKUP_INTERVAL", "server.backupInterval", "0", 0),
    ("BACKUP_TTL", "server.backupTTL", "0", 0),
    ("AUTO_BACKUP_INCLUDE_MANGA", "server.autoBackupIncludeManga", "false", False),
    ("AUTO_BACKUP_INCLUDE_CATEGORIES", "server.autoBackupIncludeCategories", "false", False),
    ("AUTO_BACKUP_INCLUDE_CHAPTERS", "server.autoBackupIncludeChapters", "false", False),
    ("AUTO_BACKUP_INCLUDE_TRACKING", "server.autoBackupIncludeTracking", "false", False),
    ("AUTO_BACKUP_INCLUDE_HISTORY", "server.autoBackupIncludeHistory", "false", False),
    ("AUTO_BACKUP_INCLUDE_CLIENT_DATA", "server.autoBackupIncludeClientData", "false", False),
    ("AUTO_BACKUP_INCLUDE_SERVER_SETTINGS", "server.autoBackupIncludeServerSettings", "false", False),
    ("FLARESOLVERR_ENABLED", "server.flareSolverrEnabled", "true", True),
    ("FLARESOLVERR_URL", "server.flareSolverrUrl", "http://solver.invalid:8191/v1?a=x&b=y",
     "http://solver.invalid:8191/v1?a=x&b=y"),
    ("FLARESOLVERR_TIMEOUT", "server.flareSolverrTimeout", "125", 125),
    ("FLARESOLVERR_SESSION_NAME", "server.flareSolverrSessionName", "test-session", "test-session"),
    ("FLARESOLVERR_SESSION_TTL", "server.flareSolverrSessionTtl", "21", 21),
    ("FLARESOLVERR_RESPONSE_AS_FALLBACK", "server.flareSolverrAsResponseFallback", "true", True),
    ("DATABASE_TYPE", "server.databaseType", "POSTGRESQL", "POSTGRESQL"),
    ("DATABASE_URL", "server.databaseUrl", "postgresql://db.invalid:5432/demo?sslmode=require&x=1",
     "postgresql://db.invalid:5432/demo?sslmode=require&x=1"),
    ("DATABASE_USERNAME", "server.databaseUsername", "db-fixture", "db-fixture"),
    ("DATABASE_PASSWORD", "server.databasePassword", SECRET + "-db", SECRET + "-db"),
    ("DATABASE_SCHEMA", "server.databaseSchema", "fixture_schema", "fixture_schema"),
    ("USE_HIKARI_CONNECTION_POOL", "server.useHikariConnectionPool", "false", False),
    ("HIKARI_MAX_POOL_SIZE", "server.hikariMaxPoolSize", "3", 3),
    ("KCEF_ENABLED", "server.kcefEnabled", "false", False),
]
FILE_VARS = {
    "SOCKS_PROXY_PASSWORD": "SOCKS_PROXY_PASSWORD_FILE",
    "AUTH_PASSWORD": "AUTH_PASSWORD_FILE",
    "DATABASE_PASSWORD": "DATABASE_PASSWORD_FILE",
    "BASIC_AUTH_PASSWORD": "BASIC_AUTH_PASSWORD_FILE",
    "SYNCYOMI_API_KEY": "SYNCYOMI_API_KEY_FILE",
}

# Config values are compared by the real HOCON parser (not coercing getters).
# The golden JSON uses literal HOCON paths as keys. Never print parsed values or
# parser exception messages, which can include text from a password assignment.
VERIFY_JAVA = """
import com.typesafe.config.ConfigException;
import com.typesafe.config.ConfigFactory;
import com.typesafe.config.ConfigParseOptions;
import com.typesafe.config.ConfigResolveOptions;
import com.typesafe.config.ConfigValueType;
import java.io.File;

class VerifyConfig {
    public static void main(String[] args) {
        try {
            var strict = ConfigParseOptions.defaults().setAllowMissing(false);
            var expected = ConfigFactory.parseFile(new File(args[1]), strict).root();
            var actual = ConfigFactory.parseFile(new File(args[0]), strict)
                .resolve(ConfigResolveOptions.noSystem());
            for (var entry : expected.entrySet()) {
                String path = entry.getKey();
                var wanted = entry.getValue();
                boolean matches = wanted.valueType() == ConfigValueType.NULL
                    ? !actual.hasPath(path)
                    : actual.hasPath(path) && wanted.equals(actual.getValue(path));
                if (!matches) {
                    System.err.println("Missing or wrong typed value: " + path);
                    System.exit(1);
                }
            }
        } catch (ConfigException e) {
            System.err.println("Cannot verify HOCON: " + e.getClass().getSimpleName());
            System.exit(2);
        }
    }
}
"""


class ConfigEnvTests(unittest.TestCase):
    def setUp(self):
        tmp = Path("/tmp/opencode")
        scratch = tempfile.TemporaryDirectory(prefix="tachi-cp3-", dir=tmp if tmp.is_dir() else None)
        self.addCleanup(scratch.cleanup)
        self.tmp = Path(scratch.name)
        self.data = self.tmp / "data-root"
        self.data.mkdir()
        self.config = self.data / "server.conf"

    def run_java(self, source, *args, environ=None):
        # Do not pass through real config overrides, credentials, or JVM agents.
        env = {"PATH": os.defpath, "LANG": "C.UTF-8"}
        env.update(environ or {})
        return subprocess.run([self.java, "-cp", str(self.jar), str(source), *map(str, args)],
                              env=env, capture_output=True, timeout=60, umask=0)

    def configure(self, overrides=None, *, fails=False, diagnostic=None):
        result = self.run_java(APP / "Configure.java", self.data, MAP, environ=overrides)
        output = result.stdout + result.stderr
        self.assertFalse(b"cp3-secret-" in output, "Configure.java exposed a test secret marker")
        self.assertEqual(result.returncode != 0, fails,
                         f"Configure.java returned {result.returncode}; output withheld")
        if diagnostic is not None:
            self.assertTrue(diagnostic.encode() in output, f"Missing diagnostic for {diagnostic}")

    def verify(self, expected):
        source = self.tmp / "VerifyConfig.java"
        golden = self.tmp / "expected.json"
        source.write_text(VERIFY_JAVA, encoding="utf-8")
        golden.write_text(json.dumps(expected), encoding="utf-8")
        result = self.run_java(source, self.config, golden)
        # Only surface diagnostics generated by the verifier itself, never raw child output.
        details = result.stderr.decode("utf-8", errors="replace").splitlines()
        safe = {f"Missing or wrong typed value: {path}" for path in expected}
        self.assertEqual(result.returncode, 0, next((line for line in details if line in safe),
                                                   "Cannot verify HOCON; output withheld"))

    def seed(self, text, mode=0o600):
        self.config.write_text(text, encoding="utf-8")
        self.config.chmod(mode)

    def fingerprint(self):
        info = self.config.stat()
        return self.config.read_bytes(), info.st_mode, info.st_ino, info.st_mtime_ns

    def assert_untouched(self, before):
        self.assertTrue(self.fingerprint() == before, "server.conf changed")

    def secret_file(self, value, name="secret file"):
        path = self.tmp / name
        path.write_text(value, encoding="utf-8")
        path.chmod(0o600)
        return str(path)

    def test_map_is_covered(self):
        expected_paths = {name: key for name, key, _, _ in PRIMARY}
        expected_paths.update({
            "TZ": "-", "SYNCYOMI_API_KEY": "-", "BASIC_AUTH_ENABLED": "server.authMode",
            "BASIC_AUTH_USERNAME": "server.authUsername", "BASIC_AUTH_PASSWORD": "server.authPassword",
        })
        rows = [line.split("\t") for line in MAP.read_text(encoding="utf-8").splitlines()
                if line and not line.startswith("#")]
        self.assertEqual(len(rows), len(expected_paths))
        self.assertEqual({name: key for name, key, _, _, _ in rows}, expected_paths)
        self.assertEqual({name: file for name, _, _, _, file in rows if file != "-"}, FILE_VARS)

    def test_fresh_copies_reference_with_headless_defaults_and_restrictive_mode(self):
        self.configure()
        with zipfile.ZipFile(self.jar) as jar:
            expected = jar.read("server-reference.conf")
        for key in (b"initialOpenInBrowserEnabled", b"systemTrayEnabled"):
            expected = expected.replace(b"server." + key + b" = true", b"server." + key + b" = false")
        self.assertTrue(self.config.read_bytes() == expected, "new server.conf differs beyond headless defaults")
        self.verify({"server.initialOpenInBrowserEnabled": False, "server.systemTrayEnabled": False})
        self.assertEqual(stat.S_IMODE(self.config.stat().st_mode), 0o600)

    def test_primary_overrides_are_typed_and_persist_after_unset(self):
        self.seed("# An older configuration with none of the mapped keys\noperatorOnly = true\n", mode=0o644)
        self.configure({name: raw for name, _, raw, _ in PRIMARY})
        self.verify({key: expected for _, key, _, expected in PRIMARY} | {"operatorOnly": True})
        self.assertEqual(stat.S_IMODE(self.config.stat().st_mode), 0o600)
        before = self.fingerprint()
        self.configure()
        self.assert_untouched(before)

    def test_hardlinked_config_validates_without_changing_shared_permissions(self):
        self.seed("# Shared configuration\nserver.port = 8123\n", mode=0o644)
        alias = self.tmp / "other-server.conf"
        os.link(self.config, alias)
        before = self.fingerprint()
        self.configure(diagnostic="Cannot restrict permissions on unchanged server.conf")
        self.assert_untouched(before)
        self.verify({"server.port": 8123})
        self.configure({"BIND_PORT": "8124"}, fails=True, diagnostic="hard-linked server.conf")
        self.assert_untouched(before)
        self.assertEqual(alias.stat().st_ino, self.config.stat().st_ino)
        self.assertEqual(stat.S_IMODE(alias.stat().st_mode), 0o644)
        self.assertEqual(list(self.data.iterdir()), [self.config], "temporary candidate was left behind")

    def test_non_utf8_comment_survives_no_override_and_blocks_rewrite(self):
        self.config.write_bytes(b"# caf\xe9 (legacy comment)\nserver.port = 8125\n")
        self.config.chmod(0o600)
        before = self.fingerprint()
        self.verify({"server.port": 8125})
        self.configure()
        self.assert_untouched(before)
        self.configure({"BIND_PORT": "8126"}, fails=True)
        self.assert_untouched(before)
        self.assertEqual(list(self.data.iterdir()), [self.config], "temporary candidate was left behind")

    def test_includes_comments_and_new_keys(self):
        include = self.data / "site.conf"
        include.write_text("server.port = 6123\ncustomName = local-reader\n", encoding="utf-8")
        self.seed('''# operator header
include required("site.conf")

server {
  # WebUI property comment
  webUIEnabled = true # operator inline comment
  globalUpdateInterval = 6.5
  webUIUpdateCheckInterval = 1.5
}
operatorSetting = ${customName}
''')
        before = self.fingerprint()
        include_before = include.read_bytes()
        self.configure()
        self.assert_untouched(before)
        overrides = {"BIND_PORT": "6124", "WEB_UI_ENABLED": "false", "UPDATE_INTERVAL": "0",
                     "WEB_UI_UPDATE_INTERVAL": "0", "FLARESOLVERR_SESSION_NAME": "new-key"}
        self.configure(overrides)
        self.verify({"server.port": 6124, "server.webUIEnabled": False, "server.globalUpdateInterval": 0,
                     "server.webUIUpdateCheckInterval": 0, "server.flareSolverrSessionName": "new-key",
                     "operatorSetting": "local-reader"})
        self.assertTrue(include.read_bytes() == include_before, "included file changed")
        for fragment in (b"# operator header", b'include required("site.conf")',
                         b"# WebUI property comment", b"# operator inline comment",
                         b"operatorSetting = ${customName}"):
            self.assertTrue(fragment in self.config.read_bytes(), "include, substitution or comment lost")
        applied = self.fingerprint()
        self.configure(overrides)
        self.assert_untouched(applied)

    def test_local_file_and_loopback_url_includes(self):
        class ConfHandler(BaseHTTPRequestHandler):
            def do_GET(self):
                if self.path != "/remote.conf":
                    self.send_error(404)
                    return
                body = b"server.port = 6125\nremoteValue = from-http\n"
                self.send_response(200)
                self.send_header("Content-Type", "text/plain")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        local = self.tmp / "local include.conf"
        local.write_text("localValue = from-file\n", encoding="utf-8")
        with ThreadingHTTPServer(("127.0.0.1", 0), ConfHandler) as server:
            thread = Thread(target=server.serve_forever, daemon=True)
            thread.start()
            try:
                urls = (local.as_uri(), f"http://127.0.0.1:{server.server_port}/remote.conf")
                includes = "".join(f"include required(url({json.dumps(url)}))\n" for url in urls)
                self.seed("server.port = 6120 # earlier assignment\n" + includes
                          + "operatorValue = ${localValue} ${remoteValue}\n")
                expected = {"operatorValue": "from-file from-http"}
                self.verify(expected | {"server.port": 6125})
                before = self.fingerprint()
                self.configure()
                self.assert_untouched(before)
                self.configure({"BIND_PORT": "6126"})
                self.verify(expected | {"server.port": 6126})
                self.assertTrue(includes in self.config.read_text(encoding="utf-8"), "URL includes changed")
            finally:
                server.shutdown()
                thread.join()

    def test_override_can_repair_unresolved_value_with_required_include(self):
        (self.data / "site.conf").write_text("operatorName = local-reader\n", encoding="utf-8")
        self.seed('''{
  include required("site.conf")
  server.port = ${MISSING_PORT}
  operatorValue = ${operatorName}
  operatorLiteral = """first line // { #
second line }"""
} # root end comment with }
''')
        before = self.fingerprint()
        self.configure(fails=True)
        self.assert_untouched(before)
        self.configure({"BIND_PORT": "6127"})
        self.verify({"server.port": 6127, "operatorValue": "local-reader",
                     "operatorLiteral": "first line // { #\nsecond line }"})
        content = self.config.read_bytes()
        for fragment in (b'include required("site.conf")', b"# root end comment"):
            self.assertTrue(fragment in content, "include or comment lost while repairing substitution")

    def test_legacy_aliases_and_modern_precedence(self):
        self.seed("server.authMode = UI_LOGIN\n")
        legacy = {"BASIC_AUTH_ENABLED": "true", "BASIC_AUTH_USERNAME": "legacy-reader",
                  "BASIC_AUTH_PASSWORD": LEGACY_SECRET}
        self.configure(legacy)
        self.verify({"server.authMode": "BASIC_AUTH", "server.authUsername": "legacy-reader",
                     "server.authPassword": LEGACY_SECRET})
        self.configure(legacy | {"BASIC_AUTH_PASSWORD_FILE": self.secret_file(FILE_SECRET + "\n\n")})
        self.verify({"server.authPassword": FILE_SECRET})
        self.configure(legacy | {"BASIC_AUTH_PASSWORD_FILE": self.secret_file(FILE_SECRET), "AUTH_MODE": "NONE",
                                 "AUTH_USERNAME": "modern-reader", "AUTH_PASSWORD": SECRET})
        self.verify({"server.authMode": "NONE", "server.authUsername": "modern-reader",
                     "server.authPassword": SECRET})
        before = self.fingerprint()
        self.configure({"BASIC_AUTH_ENABLED": "false"})
        self.assert_untouched(before)

    def test_only_overridden_legacy_hocon_keys_are_retired(self):
        self.seed(f'''# Other legacy settings must survive a partial override
server {{
  basicAuthEnabled = true
  basicAuthUsername = old-reader
  basicAuthPassword = {json.dumps(LEGACY_SECRET)}
  extensionRepos = ["https://old.invalid/index.min.json"]
}}
''')
        original = {"server.basicAuthEnabled": True, "server.basicAuthUsername": "old-reader",
                    "server.basicAuthPassword": LEGACY_SECRET,
                    "server.extensionRepos": ["https://old.invalid/index.min.json"]}
        before = self.fingerprint()
        self.configure()
        self.assert_untouched(before)
        self.configure({"AUTH_MODE": "SIMPLE_LOGIN"})
        self.verify(original | {"server.authMode": "SIMPLE_LOGIN", "server.basicAuthEnabled": None})
        self.configure({"AUTH_USERNAME": "new-reader", "AUTH_PASSWORD": SECRET, "EXTENSION_STORES": STORES})
        self.verify(dict.fromkeys(original) | {
            "server.authMode": "SIMPLE_LOGIN", "server.authUsername": "new-reader", "server.authPassword": SECRET,
            "server.extensionStores": ["https://one.invalid/index.min.json?ref=a&tag=b#fragment",
                                       "https://two.invalid/雪/index.min.json"],
        })

    def test_password_files_override_direct_values(self):
        socks_file = self.secret_file(FILE_SECRET + "-socks\n\n", "socks secret")
        auth_file = self.secret_file(FILE_SECRET + "\n\n", "auth secret")
        db_file = self.secret_file(FILE_SECRET + "-db\n\n", "db secret")
        self.configure({"SOCKS_PROXY_PASSWORD": SECRET, "SOCKS_PROXY_PASSWORD_FILE": socks_file,
                        "AUTH_PASSWORD": SECRET, "AUTH_PASSWORD_FILE": auth_file,
                        "DATABASE_PASSWORD": SECRET, "DATABASE_PASSWORD_FILE": db_file})
        self.verify({"server.socksProxyPassword": FILE_SECRET + "-socks", "server.authPassword": FILE_SECRET,
                     "server.databasePassword": FILE_SECRET + "-db"})

    def test_empty_and_ineffective_values(self):
        self.configure({"BIND_PORT": "6578", "AUTH_PASSWORD": SECRET})
        before = self.fingerprint()
        self.configure({"BIND_PORT": "", "AUTH_PASSWORD": "", "AUTH_PASSWORD_FILE": "",
                        "TZ": "Asia/Kathmandu", "SYNCYOMI_API_KEY": LEGACY_SECRET,
                        "SYNCYOMI_API_KEY_FILE": self.secret_file(FILE_SECRET)})
        self.assert_untouched(before)
        # A present file takes precedence even when its newline-trimmed value is empty.
        warning = "Ignoring empty AUTH_PASSWORD_FILE"
        self.configure({"AUTH_PASSWORD": FILE_SECRET, "AUTH_PASSWORD_FILE": self.secret_file("\n\n")},
                       diagnostic=warning)
        self.assert_untouched(before)
        self.configure({"AUTH_PASSWORD": "", "AUTH_PASSWORD_FILE": self.secret_file(""),
                        "BASIC_AUTH_PASSWORD": LEGACY_SECRET}, diagnostic=warning)
        self.verify({"server.authPassword": LEGACY_SECRET})

    def test_explicit_missing_or_non_file_secret_is_an_error(self):
        self.seed("server.port = 4567\n")
        before = self.fingerprint()
        for name, path in (("AUTH_PASSWORD_FILE", self.tmp / "missing"),
                           ("DATABASE_PASSWORD_FILE", self.data)):
            with self.subTest(name=name):
                self.configure({name: str(path), "BIND_PORT": "6789", "AUTH_PASSWORD": SECRET},
                               fails=True, diagnostic=name)
                self.assert_untouched(before)

    def test_explicit_unreadable_secret_is_an_error(self):
        self.seed("server.port = 4567\n")
        before = self.fingerprint()
        path = Path(self.secret_file(FILE_SECRET))
        path.chmod(0)
        if os.access(path, os.R_OK):
            self.skipTest("runner can read mode-000 files; run unprivileged to test access failure")
        self.configure({"SOCKS_PROXY_PASSWORD_FILE": str(path), "SOCKS_PROXY_PASSWORD": SECRET},
                       fails=True, diagnostic="SOCKS_PROXY_PASSWORD_FILE")
        self.assert_untouched(before)

    def test_invalid_overrides_leave_config_unchanged(self):
        cases = [
            ("BIND_IP", "999.0.0.1"), ("BIND_PORT", "65536"), ("SOCKS_PROXY_VERSION", "6"),
            ("SOCKS_PROXY_PORT", "0"), ("WEB_UI_ENABLED", "maybe"), ("MAX_LOG_FILES", "-1"),
            ("MAX_SOURCES_IN_PARALLEL", "21"), ("HIKARI_MAX_POOL_SIZE", "0"),
            ("WEB_UI_UPDATE_INTERVAL", "23.5"), ("UPDATE_INTERVAL", "5.5"), ("UPDATE_INTERVAL", "NaN"),
            ("JWT_TOKEN_EXPIRY", "not a duration"), ("MAX_LOG_FILE_SIZE", "5 parsecs"),
            ("BACKUP_TIME", "24:99"), ("AUTH_MODE", "LDAP"), ("WEB_UI_FLAVOR", "OTHER"),
            ("WEB_UI_CHANNEL", "OTHER"), ("DATABASE_TYPE", "MYSQL"),
            ("EXTENSION_STORES", "{}"), ("EXTENSION_STORES", "[1]"), ("EXTENSION_STORES", "["),
            ("DOWNLOAD_CONVERSIONS", "[]"), ("DOWNLOAD_CONVERSIONS", '{"image/webp" = "text"}'),
            ("DOWNLOAD_CONVERSIONS", '{default = {target = ""}}'),
            ("DOWNLOAD_CONVERSIONS", '{default = {target = "image/jpeg", compressionLevel = 1.01}}'),
            ("DOWNLOAD_CONVERSIONS", '{default = {target = "image/jpeg", callTimeout = "soon"}}'),
            ("DOWNLOAD_CONVERSIONS", '{default = {target = "image/jpeg", headers = {"X-Example" = 8}}}'),
        ]
        self.seed("# original\nserver.port = 4567\n")
        before = self.fingerprint()
        for name, value in cases:
            with self.subTest(name=name):
                self.configure({"BIND_PORT": "8901", "AUTH_PASSWORD": SECRET, name: value},
                               fails=True, diagnostic=name)
                self.assert_untouched(before)

    def test_empty_structured_values_clear_existing_settings(self):
        self.seed('''server {
  downloadConversions = {
    default = {target = "image/jpeg"}
  } # conversion comment
  extensionStores = [
    "https://old.invalid/index.min.json"
  ] # store comment
}
''')
        self.configure({"DOWNLOAD_CONVERSIONS": "{}", "EXTENSION_STORES": "[]"})
        self.verify({"server.downloadConversions": {}, "server.extensionStores": []})
        content = self.config.read_bytes()
        self.assertTrue(b"# conversion comment" in content, "conversion comment lost")
        self.assertTrue(b"# store comment" in content, "store comment lost")

    def test_invalid_candidate_does_not_replace_valid_original(self):
        self.seed('''server.downloadConversions.default = {target = "image/jpeg"}
operatorConversion = ${server.downloadConversions.default.target}
''')
        self.verify({"operatorConversion": "image/jpeg"})
        self.configure({"BIND_PORT": "7654"})  # A prior write can leave a valid lock file.
        before = self.fingerprint()
        files_before = set(self.data.iterdir())
        self.configure({"DOWNLOAD_CONVERSIONS": "{}"}, fails=True)
        self.assert_untouched(before)
        self.assertEqual(set(self.data.iterdir()), files_before, "temporary candidate was left behind")

    def test_invalid_original_stays_untouched_without_new_files(self):
        self.seed("server { malformed =\n")
        before = self.fingerprint()
        self.configure({"AUTH_PASSWORD": SECRET}, fails=True)
        self.assert_untouched(before)
        self.assertEqual(list(self.data.iterdir()), [self.config], "temporary candidate was left behind")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("jar", type=Path, nargs="?", default=os.environ.get("SUWAYOMI_JAR"))
    parser.add_argument("test", nargs="*", help="optional unittest names after the JAR argument")
    parser.add_argument("--java", default="java", help="Java executable (default: java on PATH)")
    args = parser.parse_args()
    if not args.jar or not args.jar.is_file():
        parser.error("provide an installed Suwayomi JAR as an argument or in SUWAYOMI_JAR")
    java = shutil.which(args.java)
    if not java:
        parser.error("Java executable not found; use --java to select a JDK")
    if not (APP / "Configure.java").is_file() or not MAP.is_file():
        parser.error("Configure.java or environment.tsv is missing from the source tree")
    ConfigEnvTests.jar = args.jar.resolve()
    ConfigEnvTests.java = str(Path(java).absolute())
    unittest.main(argv=[sys.argv[0], *args.test], verbosity=2)
