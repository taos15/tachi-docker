#!/usr/bin/env python3
"""Inventory fixed upstream sources as data; compare without running upstream code."""

import argparse
import json
import os
from pathlib import Path
import re
import shlex
import subprocess
import sys
import tempfile
from zipfile import BadZipFile, ZipFile


ROOT = Path(__file__).resolve().parents[1]
BASELINE = ROOT / "tests/fixtures/upstream-compat.json"
ENVIRONMENT = ROOT / "root/app/suwayomi-server/environment.tsv"
DOCKER_REPO = "Suwayomi/Suwayomi-Server-docker"
DOCKER_FILES = ("README.md", "scripts/startup_script.sh", "Dockerfile")
TEXT_LIMIT = 1024 * 1024
NAME = r"[A-Z][A-Z0-9_]*"
PROPERTY = r"[a-zA-Z0-9_-]+(?:\.[a-zA-Z0-9_-]+)*"
EXACT_TAG = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")
SHA = re.compile(r"[0-9a-f]{40}")
GROUPS = ("docs", "docs_deprecated", "mappings", "aliases", "files", "env_defaults",
          "startup_defaults", "sed_fallbacks", "startup_rewrites", "reference", "options", "runtime")


class SourceError(Exception):
    pass


def require(condition, message):
    if not condition:
        raise SourceError(message)


def unique(out, key, value, source):
    require(key not in out, f"duplicate {key!r} in {source}")
    out[key] = value


def documented_env(text):
    docs, deprecated = {}, {}
    in_table, section = False, None
    for line in text.splitlines():
        heading = re.match(r"^(#{1,6})\s+(.+?)\s*#*\s*$", line)
        if heading:
            if section is not None and len(heading[1]) <= section:
                break
            if heading[2].lower() == "environment variables":
                section = len(heading[1])
        if section is None:
            continue
        if not line.strip().startswith("|"):
            in_table = False
            continue
        # The third cell may contain pipes in links, code, or prose.
        cells = line.strip().split("|", 3)
        if len(cells) != 4 and not in_table:
            continue
        require(len(cells) == 4, "malformed README environment table row")
        _, name, default, description = cells
        name, default = name.strip(), default.strip()
        if name.lower() in ("variable", "environment variable") and "description" in description.lower():
            in_table = True
            continue
        if not in_table or re.fullmatch(r"[:\-]+", name):
            continue
        struck_out = name.startswith("~~") and name.endswith("~~")
        name = name.strip("*`~ ")
        require(re.fullmatch(NAME, name), f"unrecognized README environment row: {name!r}")
        unique(docs, name, default.strip("` "), "README environment table")
        # Only row-level status, not prose about a deprecated setting this row replaces.
        description = description.strip().lstrip("[*_( ")
        status = r"(?:deprecated|no longer supported)\b"
        if struck_out or re.match(rf"(?:this (?:variable|setting)|`?{name}`?)\s+is\s+{status}|"
                                  rf"{status}(?=$|[\s]*[*.|_:;!,()\-]|\s+(?:in|since|as of|use|and)\b)",
                                  description, re.IGNORECASE):
            deprecated[name] = True
    require(docs, "no recognizable README environment variable table")
    return docs, deprecated


def source_lines(text):
    """Ignore whole-line comments and join continuations; never interpret shell."""
    return re.sub(r"\\\n\s*", " ", "\n".join(
        line for line in text.splitlines() if not line.lstrip().startswith("#")
    )).splitlines()


def substitution(spec):
    """Return the match and replacement of one upstream sed/perl substitution."""
    require(len(spec) > 2 and spec[0] == "s" and spec[1] in "/|",
            f"unrecognized server.conf substitution: {spec!r}")
    delimiter = spec[1]
    fields, start = [], 2
    for token in re.finditer(r"\\.|[^\\]", spec[2:]):
        if token[0] == delimiter:
            fields.append(spec[start:2 + token.start()])
            start = 2 + token.end()
            if len(fields) == 2:
                return fields
    raise SourceError(f"incomplete server.conf substitution: {spec!r}")


def shell_env(value):
    return re.findall(rf"(?<!\\)\$\{{?({NAME})(?![a-zA-Z0-9_])", value)


def startup_inventory(text):
    mappings, aliases, files, defaults, rewrites, assignments = {}, {}, {}, {}, {}, {}
    sed_fallbacks = {}
    replacements = []
    for line in source_lines(text):
        line = line.strip()
        # Upstream implements file support by exporting cat's result (not by mentioning _FILE).
        file_read = re.fullmatch(
            rf'''(?:export\s+)?({NAME})=("?)\$\(\s*cat\s+(?:--\s+)?"(\$(?:\{{{NAME}\}}|{NAME}))"'''
            r'''\s*\)\2\s*;?\s*(?:#.*)?''', line)
        if file_read:
            dest, _, expression = file_read.groups()
            source = shell_env(expression)[0]
            if source.endswith("_FILE"):
                unique(files, source, dest, "startup file reads")
            continue
        assignment = re.fullmatch(rf'(?:export\s+)?({NAME})="(.*)"\s*;?\s*(?:#.*)?', line)
        if assignment:
            name, expression = assignment.groups()
            assignments[name] = expression
        quoted_command = re.match(r'''(sed|perl)(?:\s+-\S+)+\s+(["'])''', line)
        if not re.match(r"(?:sed|perl)\s", line):
            continue
        args = shlex.split(line, comments=True)
        if not any(arg == "server.conf" or arg.endswith("/server.conf") for arg in args[1:]):
            continue
        require(quoted_command, "unrecognized sed/perl invocation editing server.conf")
        command, quote = quoted_command.groups()
        script = next(arg for arg in args[1:] if not arg.startswith("-"))
        before, after = substitution(script)
        key_pattern = rf"^\^?({PROPERTY})\s*[:=]\s*"
        old_key = re.match(key_pattern, before.replace(r"\.", "."))
        write = re.match(key_pattern, after)
        require(old_key and write, f"unrecognized server.conf substitution: {script!r}")
        key = write[1]
        if old_key[1] != key:
            rewrites.setdefault(old_key[1], set()).add(key)
        value = after[write.end():].split(" #", 1)[0].strip()
        names = re.findall(rf"\$ENV\{{({NAME})\}}", value) if command == "perl" else (
            shell_env(value) if quote == '"' else [])
        if command == "sed" and quote == '"':
            # Keep literal ${VAR:-word} (or ${VAR-word}) fallbacks, including sed backrefs.
            fallbacks = re.findall(rf"(?<!\\)\$\{{{NAME}:?-[^{{}}]*\}}", value)
            if fallbacks:
                sed_fallbacks.setdefault(key, []).extend(fallbacks)
        if names:
            replacements.append((key, names))
        else:
            defaults[key] = value

    env_defaults = {}
    for name, expression in assignments.items():
        self_default = re.fullmatch(rf"\$\{{{name}:-(.*)\}}", expression)
        if self_default:
            env_defaults[name] = self_default[1]

    for key, names in replacements:
        for name in names:
            if name not in assignments or name in env_defaults:
                mappings.setdefault(name, set()).add(key)
                continue
            # Used by *_VAL for canonical-first and BASIC_AUTH_* fallback.
            expression = assignments[name]
            fallback = re.fullmatch(rf"\$\{{({NAME}):-(.*)\}}", expression)
            require(fallback, f"unrecognized startup mapping helper: {name}")
            canonical, rule = fallback.groups()
            alias_names = shell_env(rule)
            require(len(alias_names) == 1, f"unrecognized startup fallback for {canonical}")
            alias = alias_names[0]
            mapping = [canonical, rule]
            require(aliases.setdefault(alias, mapping) == mapping, f"ambiguous startup alias {alias}")
            for public_name in (canonical, alias):
                mappings.setdefault(public_name, set()).add(key)

    require(mappings, "no recognizable startup configuration mappings")
    return {"mappings": {name: sorted(paths) for name, paths in mappings.items()}, "aliases": aliases,
            "files": files, "env_defaults": env_defaults, "startup_defaults": defaults,
            "sed_fallbacks": sed_fallbacks, "startup_rewrites": {name: sorted(paths) for name, paths in rewrites.items()}}


def docker_runtime(text):
    stages = []
    for line in source_lines(text):
        if re.match(r"FROM\s", line, re.IGNORECASE):
            args = shlex.split(line, comments=True)
            image = next(arg for arg in args[1:] if not arg.startswith("--"))
            stages.append({"image": image, "packages": {}, "defaults": {}})
        elif stages and re.match(r"ARG\s+TACHIDESK_KCEF(?:\s|=|$)", line, re.IGNORECASE):
            args = shlex.split(line, comments=True)
            value = args[1].partition("=")
            require(len(args) == 2 and re.fullmatch(r"[a-zA-Z0-9_-]*", value[2]),
                    "non-literal TACHIDESK_KCEF ARG in upstream Dockerfile")
            unique(stages[-1]["defaults"], "tachidesk_kcef_arg_default", value[2] if value[1] else None,
                   "upstream Dockerfile stage")
        elif stages and re.match(r"RUN\s", line, re.IGNORECASE):
            # Parse literal apt install commands, including installs in a conditional RUN.
            for match in re.finditer(r"(?:^RUN\s+|&&\s*|;\s*|\bthen\s+)(?:apt-get|apt)\s+"
                                     r"(?:-\S+\s+)*install\s+([^;&|]+)", line, re.IGNORECASE):
                packages = [word for word in shlex.split(match[1], comments=True) if not word.startswith("-")]
                require(packages and all(re.fullmatch(r"[a-z0-9][a-z0-9.+:=~/-]*", pkg) for pkg in packages),
                        "non-literal package list in upstream Dockerfile")
                mode = "conditional" if re.search(r"\b(?:if|then|else)\s", line[:match.end(1)]) else "always"
                stages[-1]["packages"].setdefault(mode, set()).update(packages)
    require(stages, "no recognizable runtime stage in upstream Dockerfile")
    runtime = stages[-1]
    return {"image": runtime["image"], **runtime["defaults"], **{
        f"{mode}_packages": sorted(packages) for mode, packages in runtime["packages"].items()
    }}


# This is an inventory of upstream's dotted, top-level HOCON assignments, not a
# general HOCON parser. Includes/substitutions are never resolved or fetched.
HOCON_TOKEN = re.compile(r'\s+|(?:#|//)[^\r\n]*|"(?:[^"\\\r\n]|\\.)*"|\$\{[^}\r\n]+\}|'
                         r'[][{},]|[^\s"\[\]{},#]+')


def reference_tokens(line):
    items, end = [], 0
    for token in HOCON_TOKEN.finditer(line):
        require(token.start() == end, f"unrecognized server-reference.conf value: {line!r}")
        end = token.end()
        if token[0].startswith(("#", "//")):
            return items, line[:token.start()].strip().rstrip(","), token[0]
        if not token[0].isspace():
            items.append(token[0])
    require(end == len(line), f"unrecognized server-reference.conf value: {line!r}")
    return items, line.strip().rstrip(","), ""


def value_type(items):
    first = items[0]
    if first in ("[", "{"):
        return "array" if first == "[" else "object"
    if any(item.startswith("${") for item in items):
        return "unknown"
    if len(items) == 1:
        if first in ("true", "false"):
            return "bool"
        if first == "null":
            return "null"
        if re.fullmatch(r"-?\d+", first):
            return "int"
        if re.fullmatch(r"-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?", first):
            return "decimal"
    return "string"


def reference_inventory(text):
    reference, options = {}, {}
    key, items, stack = None, [], []
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith(("#", "//")):
            continue
        if key is None:
            match = re.fullmatch(rf"({PROPERTY})\s*[:=]\s*(.*)", line)
            require(match, f"expected dotted assignment in server-reference.conf: {line!r}")
            key, line = match.groups()
        start_items, value, comment = reference_tokens(line)
        for token in start_items:
            if token in ("[", "{"):
                stack.append({"[": "]", "{": "}"}[token])
            elif token in ("]", "}"):
                require(stack and stack.pop() == token, f"unbalanced reference value for {key}")
        items.extend(start_items)
        if not stack:
            if items and items[-1] == ",":
                items.pop()
            require(items, f"missing reference value for {key}")
            kind = value_type(items)
            default = " ".join(items) if kind in ("object", "array") else value
            unique(reference, key, [kind, default], "server-reference.conf")
            # Check only actual option lists adjacent to a default, not prose mentions.
            option = re.search(r";\s*options:\s*([\w, ]+)$", comment)
            if option:
                options[key] = sorted(word.strip() for word in option[1].split(","))
            key, items = None, []
    require(reference and key is None, "empty or incomplete server-reference.conf")
    return reference, options


def jar_inventory(path, tag):
    with ZipFile(path) as jar:
        def member(name):
            matches = [info for info in jar.infolist() if info.filename == name]
            require(len(matches) == 1 and matches[0].file_size <= TEXT_LIMIT, f"missing or invalid JAR member {name!r}")
            return jar.read(matches[0]).decode("utf-8")

        manifest_text = member("META-INF/MANIFEST.MF").replace("\r\n", "\n")
        manifest = dict(line.split(": ", 1) for line in manifest_text.partition("\n\n")[0]
                        .replace("\n ", "").splitlines() if ": " in line)
        require(manifest.get("Specification-Version") == tag, "JAR Specification-Version does not match exact tag")
        main = manifest.get("Main-Class", "")
        require(re.fullmatch(r"suwayomi\.[a-zA-Z0-9_.$]+", main), "unrecognized Main-Class in preview JAR")
        main_class = main.replace(".", "/") + ".class"
        classes = [info for info in jar.infolist() if info.filename.startswith("suwayomi/")
                   and info.filename.endswith(".class")]
        require(sum(info.filename == main_class for info in classes) == 1, "missing or duplicate JAR main class")
        major, preview = 0, False
        for info in classes:
            with jar.open(info) as bytecode:
                header = bytecode.read(8)
            require(len(header) == 8 and header[:4] == b"\xca\xfe\xba\xbe", f"invalid class header {info.filename!r}")
            major = max(major, int.from_bytes(header[6:8], "big"))
            preview |= header[4:6] == b"\xff\xff"
        require(major >= 45, "no recognizable Suwayomi class-file version")
        reference, options = reference_inventory(member("server-reference.conf"))
        # This is the application bytecode floor, not a full runtime compatibility claim.
        runtime = {"app_class_java": major - 44, "app_preview_bytecode": preview,
                   "manifest_jbr_release": manifest.get("X-JBR-Release")}
        return reference, options, runtime


def inventory(docker, sha, jar, tag):
    require(SHA.fullmatch(sha), "expected full 40-character Docker SHA")
    require(EXACT_TAG.fullmatch(tag) and tag != "latest", "expected exact preview release tag (not latest)")
    docs, deprecated = documented_env(docker["README.md"])
    startup = startup_inventory(docker["scripts/startup_script.sh"])
    runtime = docker_runtime(docker["Dockerfile"])
    reference, options, jar_runtime = jar_inventory(jar, tag)
    return {"schema": 1, "docker_sha": sha, "preview_tag": tag, "inventory": {
        "docs": docs, "docs_deprecated": deprecated, **startup,
        "reference": reference, "options": options,
        "runtime": {**runtime, **jar_runtime},
    }}


def read_json(path):
    def object_pairs(pairs):
        out = {}
        for key, value in pairs:
            unique(out, key, value, path)
        return out

    document = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=object_pairs)
    data = document["inventory"]
    require(document["schema"] == 1 and SHA.fullmatch(document["docker_sha"])
            and EXACT_TAG.fullmatch(document["preview_tag"]) and document["preview_tag"] != "latest"
            and set(data) == set(GROUPS) and all(isinstance(group, dict) for group in data.values()),
            f"invalid inventory schema: {path}")
    require(all(data[group] for group in ("docs", "mappings", "reference", "runtime")), f"incomplete inventory: {path}")
    return document


def write_json(document, file):
    # Keep one normalized entry per line for small, reviewable baseline diffs.
    def line(value):
        return json.dumps(value, sort_keys=True)

    groups = document["inventory"]
    print("{", file=file)
    for key in ("schema", "docker_sha", "preview_tag"):
        print(f"  {line(key)}: {line(document[key])},", file=file)
    print('  "inventory": {', file=file)
    for index, name in enumerate(GROUPS):
        comma = "," if index < len(GROUPS) - 1 else ""
        rows = ",\n".join(f"      {line(key)}: {line(value)}" for key, value in sorted(groups[name].items()))
        print(f"    {line(name)}: {{\n{rows}\n    }}{comma}" if rows else f"    {line(name)}: {{}}{comma}", file=file)
    print("  }\n}", file=file)


def read_environment():
    rows = {}
    for line in ENVIRONMENT.read_text(encoding="utf-8").splitlines():
        if not line or line.startswith("#"):
            continue
        name, path, kind, rule, file_var = line.split("\t")
        require(re.fullmatch(NAME, name) and (path == "-" or re.fullmatch(PROPERTY, path))
                and kind in {"array", "bool", "decimal", "deprecated", "enum", "int", "legacy-mode",
                             "legacy-string", "object", "string", "timezone"}
                and (file_var == "-" or re.fullmatch(NAME, file_var)), f"invalid environment.tsv row: {name!r}")
        unique(rows, name, (path, kind, rule, file_var), ENVIRONMENT)
    require(rows, "environment.tsv contains no settings")
    return rows


def compare(candidate, baseline, rows):
    actual, reviewed = candidate["inventory"], baseline["inventory"]
    issues, notes = [], []

    def show(value):
        return json.dumps(value, sort_keys=True)

    for group in GROUPS:
        before, after = reviewed[group], actual[group]
        label = group.replace("_", " ")
        for key in sorted(before.keys() | after.keys()):
            if key not in before:
                issues.append(f"{label}: added {key} ({show(after[key])})")
            elif key not in after:
                issues.append(f"{label}: removed {key} (was {show(before[key])})")
            elif before[key] != after[key]:
                destination = notes if group == "docs" else issues
                if group == "runtime" and key.endswith("_packages"):
                    removed = sorted(set(before[key]) - set(after[key]))
                    added = sorted(set(after[key]) - set(before[key]))
                    issues.append(f"{label}: changed {key}: added {show(added)}, removed {show(removed)}")
                else:
                    destination.append(f"{label}: changed {key}: {show(before[key])} -> {show(after[key])}")

    removed = reviewed["mappings"].keys() - actual["mappings"].keys()
    added = actual["mappings"].keys() - reviewed["mappings"].keys()
    for old in sorted(removed):
        for new in sorted(added):
            if reviewed["mappings"][old] == actual["mappings"][new]:
                notes.append(f"possible variable rename: {old} -> {new} (same configuration path)")

    for old, targets in sorted(actual["startup_rewrites"].items()):
        if old not in actual["reference"]:
            notes.append(f"startup rewrite for {old} (to {', '.join(targets)}) may not match the preview reference")

    for name in sorted((actual["docs"].keys() | actual["mappings"].keys() | actual["env_defaults"].keys()) - rows.keys()):
        issues.append(f"{name} is not supported by environment.tsv")
    expected_files = {file_var: name for name, (_, _, _, file_var) in rows.items() if file_var != "-"}
    for file_var in sorted(actual["files"].keys() | expected_files.keys()):
        if actual["files"].get(file_var) != expected_files.get(file_var):
            issues.append(f"{file_var} file support differs from environment.tsv: "
                          f"expected {show(expected_files.get(file_var))}, found {show(actual['files'].get(file_var))}")

    for name, (path, kind, rule, file_var) in sorted(rows.items()):
        paths = set(actual["mappings"].get(name, []))
        if kind == "deprecated":
            if paths or name in actual["docs"]:
                issues.append(f"{name} is deprecated locally but upstream now maps or documents it")
            elif actual["files"].get(file_var) == name:
                notes.append(f"{name}: upstream reads {file_var} but has no setting; deprecated locally")
        elif kind == "timezone":
            if name not in actual["env_defaults"] or paths:
                issues.append(f"{name}: expected a startup environment default, not a HOCON mapping")
        else:
            extras = paths - {path}
            legacy = kind.startswith("legacy-")
            known_legacy = (legacy and paths == set(reviewed["mappings"].get(name, []))
                            and extras.isdisjoint(actual["reference"]))
            if path not in paths or (extras and not known_legacy):
                issues.append(f"{name}: environment.tsv maps to {path}, upstream writes {show(sorted(paths))}")
            elif extras:
                notes.append(f"{name}: upstream legacy alias also writes removed {', '.join(sorted(extras))}; ignored locally")
            if legacy:
                continue  # Canonical row verifies the type; alias input can have a different type.
            observed = actual["reference"].get(path)
            if observed is None:
                issues.append(f"{name}: {path} is absent from the preview server-reference.conf")
            else:
                compatible = {"enum": {"string"}, "decimal": {"int", "decimal"}}.get(kind, {kind})
                if observed[0] not in compatible:
                    if observed[0] == "unknown":
                        notes.append(f"{name}: cannot infer {path} type from an unresolved reference substitution")
                    else:
                        issues.append(f"{name}: environment.tsv type {kind} disagrees with {path} reference type {observed[0]}")
            if kind == "enum" and path in actual["options"] and set(actual["options"][path]) != set(rule.split(",")):
                issues.append(f"{name}: documented reference enum options differ from environment.tsv")
            doc = actual["docs"].get(name)
            if doc in ("true", "false") and kind in ("int", "decimal"):
                notes.append(f"{name}: upstream README gives a boolean default, but environment.tsv and the JAR expect a number")
    return issues, notes


def fetch(url, *, api=False):
    args = ["curl", "--disable", "--fail", "--silent", "--show-error", "--proto", "=https",
            "--retry", "2", "--retry-max-time", "35", "--connect-timeout", "10", "--max-time", "30",
            "--max-filesize", str(TEXT_LIMIT)]
    headers = None
    if api:
        token = os.environ.get("GH_TOKEN", "")
        require(not any(char in token for char in "\r\n\0"), "invalid GitHub API authorization header")
        headers = b"Accept: application/vnd.github+json\nCache-Control: no-cache\n"
        if token:
            headers += b"Authorization: Bearer " + os.fsencode(token) + b"\n"
        args += ["--header", "@-"]
    result = subprocess.run([*args, url], input=headers, check=False, stdout=subprocess.PIPE, timeout=75)
    require(result.returncode == 0 and 0 < len(result.stdout) <= TEXT_LIMIT, f"failed fetching {url}")
    return result.stdout.decode("utf-8")


def discover(jar, tag):
    require(EXACT_TAG.fullmatch(tag) and tag != "latest", "expected exact preview release tag (not latest)")
    commits = json.loads(fetch(f"https://api.github.com/repos/{DOCKER_REPO}/commits?per_page=1", api=True))
    sha = commits[0]["sha"]
    require(SHA.fullmatch(sha), "invalid default-branch Docker SHA from GitHub")
    docker = {name: fetch(f"https://raw.githubusercontent.com/{DOCKER_REPO}/{sha}/{name}") for name in DOCKER_FILES}
    if jar is not None:
        return inventory(docker, sha, jar, tag)
    with tempfile.TemporaryDirectory(prefix="upstream-compat-") as work:
        jar = Path(work) / "Suwayomi-Server.jar"
        result = subprocess.run(["sh", ROOT / "scripts/suwayomi-release.sh", "download", tag, jar], timeout=420)
        require(result.returncode == 0, f"failed downloading exact preview JAR for {tag}")
        return inventory(docker, sha, jar, tag)


def main():
    parser = argparse.ArgumentParser(description=__doc__, epilog="Exit: 0 clean/informational, "
                                     "1 actionable drift, 2 source/tooling failure. Docker SHA and preview tag "
                                     "are independent observations, not a paired upstream release.")
    commands = parser.add_subparsers(dest="command", required=True)
    check = commands.add_parser("check", help="compare a normalized inventory offline")
    check.add_argument("inventory", type=Path)
    local = commands.add_parser("snapshot", help="normalize local Docker sources and an exact preview JAR, offline")
    local.add_argument("--docker-dir", required=True, type=Path)
    local.add_argument("--docker-sha", required=True)
    local.add_argument("--tag", required=True)
    local.add_argument("--jar", required=True, type=Path)
    live = commands.add_parser("live", help="inspect default-branch Docker sources and an exact preview JAR")
    live.add_argument("--tag", required=True, help="exact preview release tag (not latest)")
    live.add_argument("--jar", type=Path, help="reuse a previously verified JAR for this exact tag")
    live.add_argument("--output", type=Path, help="write observed normalized inventory for review (even with drift)")
    args = parser.parse_args()
    try:
        if args.command == "snapshot":
            docker = {name: (args.docker_dir / name).read_text(encoding="utf-8") for name in DOCKER_FILES}
            write_json(inventory(docker, args.docker_sha, args.jar, args.tag), sys.stdout)
            return 0
        candidate = discover(args.jar, args.tag) if args.command == "live" else read_json(args.inventory)
        baseline = read_json(BASELINE)
        issues, notes = compare(candidate, baseline, read_environment())
        if args.command == "live" and args.output is not None:
            with args.output.open("x", encoding="utf-8") as output:
                write_json(candidate, output)
    except subprocess.TimeoutExpired:
        print("Upstream compatibility source/tooling failure: subprocess timed out", file=sys.stderr)
        return 2
    except (SourceError, OSError, ValueError, TypeError, AttributeError, IndexError, KeyError,
            StopIteration, RuntimeError, BadZipFile) as exc:
        print(f"Upstream compatibility source/tooling failure: {str(exc)!r}", file=sys.stderr)
        return 2
    print(f"Docker snapshot {candidate['docker_sha']}; preview JAR {candidate['preview_tag']} "
          "(independent sources, not a paired release).")
    print(f"Reviewed baseline Docker {baseline['docker_sha']}; preview JAR {baseline['preview_tag']}.")
    for note in notes:
        print(f"INFO: {note}")
    for issue in issues:
        print(f"DRIFT: {issue}")
    print(f"Upstream compatibility: {len(issues)} actionable difference(s), {len(notes)} informational.")
    return 1 if issues else 0


if __name__ == "__main__":
    sys.exit(main())
