#!/usr/bin/env python3
"""Run: python3 tests/test-solver-integration.py CANDIDATE_IMAGE

Requires Docker, Python 3, and the candidate and two pinned solver images
available locally. No images are pulled. Uses an internal Docker network with
no published ports, disposable /config volumes, and fabricated HTTP responses.
"""

import argparse
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import signal
import socket
import subprocess
import sys
import time
import uuid


SOLVERS = {
    "flare": ("ghcr.io/flaresolverr/flaresolverr:v3.5.2", "3.5.2", 18191),
    "byparr": ("ghcr.io/thephaseless/byparr:3.1.1", "3.1.1", 18192),
}
LANES = ("disabled", "flare", "byparr", "fallback")
ORIGIN = "fixture-origin:18763"
RECORDER = "fixture-wire:18864"
TIMEOUT = 37  # Seconds in Suwayomi, milliseconds on the wire.
SESSION = "cp4-fixture-session"
TTL = 23
COOKIE = "cf_clearance=local-fixture"
WIRE_FIELDS = ("cmd", "url", "maxTimeout", "session", "session_ttl_minutes", "returnOnlyCookies")
NO_PROXY_ENV = tuple(part for name in ("HTTP_PROXY", "HTTPS_PROXY", "FTP_PROXY", "ALL_PROXY", "NO_PROXY")
                     for key in (name, name.lower())
                     for part in ("--env", f"{key}={'*' if name == 'NO_PROXY' else ''}"))


def store_path(lane):
    return f"/{lane}/repo.json"


def store_url(lane):
    return f"http://{ORIGIN}{store_path(lane)}"


def store_name(lane):
    return f"CP4 fixture {lane}"


def store_body(lane):
    return json.dumps({
        "index_v2": None,
        "meta": {
            "name": store_name(lane), "shortName": None,
            "website": f"http://{ORIGIN}/", "signingKeyFingerprint": "a" * 64,
        },
    }).encode()


def record(**event):
    print(json.dumps(event), flush=True)


class Fixture(BaseHTTPRequestHandler):
    def log_message(self, *_):
        pass  # Structured evidence is emitted by the handlers.

    def reply(self, status, body, media="text/plain", headers=()):
        self.send_response_only(status)
        self.send_header("Content-Type", media)
        self.send_header("Content-Length", str(len(body)))
        for key, value in headers:
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        lane = next((lane for lane in LANES if self.path == store_path(lane)), None)
        if self.server.server_port != 18763 or lane is None:
            self.reply(404, b"Not a fixture store")
            return
        peer = self.client_address[0]
        cookie = self.headers.get("Cookie", "")
        if lane in SOLVERS and peer == socket.gethostbyname(f"solver-{lane}"):
            status = 200
            body = b"<!doctype html><title>CP4 fixture</title><p>local fixture</p>"
            media = "text/html"
            headers = (("Set-Cookie", f"{COOKIE}; Path=/{lane}/"),)
        elif lane in SOLVERS and COOKIE in cookie.split("; "):
            status, body, media, headers = 200, store_body(lane), "application/json", ()
        else:
            # Only the JVM gets these fabricated headers. The browser gets an
            # ordinary local page and does not encounter a challenge.
            status, body, media = 503, b"Synthetic response", "text/plain"
            headers = (("Server", "cloudflare"), ("cf-mitigated", "challenge"))
        fixture_cookie = COOKIE if COOKIE in cookie.split("; ") else "<unexpected>" if cookie else ""
        record(kind="origin", lane=lane, peer=peer, status=status, cookie=fixture_cookie,
               user_agent=self.headers.get("User-Agent"))
        self.reply(status, body, media, headers)

    def do_POST(self):
        lane = next((lane for lane in LANES if self.path == f"/{lane}/v1"), None)
        raw = self.rfile.read(int(self.headers.get("Content-Length", "0")))
        body = json.loads(raw)
        # No generic proxy: neither a caller-provided upstream nor a target
        # outside this exact fixture lane can be sent to a solver.
        if (self.server.server_port != 18864 or lane not in (*SOLVERS, "fallback")
                or body.get("cmd") != "request.get" or body.get("url") != store_url(lane)
                or body.get("proxy") is not None):
            record(kind="rejected-call", lane=lane)
            self.reply(400, b"Not an allowed fixture request")
            return
        wire = {key: body.get(key) for key in WIRE_FIELDS}
        if wire["session"] != SESSION:
            wire["session"] = "<unexpected>"
        record(kind="call", lane=lane, path=self.path, host=self.headers.get("Host"),
               peer=self.client_address[0], body=wire)
        if lane == "fallback":
            # Protocol control: Chromium wraps the real browser response in
            # HTML, but addExtensionStore needs a raw JSON store body.
            status = 200
            response = json.dumps({
                "status": "ok", "message": "Challenge not detected!",
                "solution": {"url": store_url(lane), "status": 200, "cookies": [],
                             "userAgent": "cp4-fixture", "response": store_body(lane).decode()},
                "startTimestamp": 0, "endTimestamp": 1, "version": "fixture-only",
            }).encode()
        else:
            connection = HTTPConnection(f"solver-{lane}", SOLVERS[lane][2], timeout=TIMEOUT + 5)
            try:
                connection.request("POST", "/v1", raw, {"Content-Type": "application/json"})
                upstream = connection.getresponse()
                status, response = upstream.status, upstream.read()
            finally:
                connection.close()
        record(kind="response", lane=lane, status=status, body=json.loads(response))
        self.reply(status, response, "application/json")


def serve_fixture():
    # The two aliases share a container, but origin and recorder listen on
    # distinct ports. Use a thread for each request so the solver can reach
    # the fixture while its API request waits for the browser.
    from threading import Thread

    with ThreadingHTTPServer(("0.0.0.0", 18763), Fixture) as origin:
        with ThreadingHTTPServer(("0.0.0.0", 18864), Fixture) as recorder:
            Thread(target=origin.serve_forever, daemon=True).start()
            record(kind="ready")
            recorder.serve_forever()


class Failure(Exception):
    pass


def require(condition, message):
    if not condition:
        raise Failure(message)


def docker(*args, body=None, check=True, timeout=45):
    result = subprocess.run(("docker", *args), input=body, text=True, capture_output=True,
                            timeout=timeout)
    if check and result.returncode:
        raise Failure(f"docker {' '.join(args)}: {result.stderr.strip()}")
    return result


def wait_for(description, probe):
    deadline = time.monotonic() + 120
    while not probe():
        require(time.monotonic() < deadline, f"timed out waiting for {description}")
        time.sleep(1)


class Sandbox:
    def __init__(self):
        self.prefix = f"tachi-solver-{uuid.uuid4().hex}"
        self.label = f"io.tachi-docker.solver-test={self.prefix}"
        self.network = None
        self.volumes = []
        self.containers = {}

    def create_network(self):
        self.network = docker("network", "create", "--internal", "--label", self.label,
                              self.prefix).stdout.strip()

    def new_container(self, lane, image, *options, command=()):
        name = f"{self.prefix}-{lane}"
        # Override any proxies injected from the Docker client configuration.
        container = docker("container", "create", "--pull=never", "--network", self.network,
                           "--label", self.label, "--name", name, *NO_PROXY_ENV, *options, image,
                           *command).stdout.strip()
        self.containers[container] = lane
        return container

    def ip(self, container):
        return docker("container", "inspect", "--format",
                      "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}",
                      container).stdout.strip()

    def fixture(self, image):
        container = self.new_container(
            "fixture", image, "--network-alias", "fixture-origin", "--network-alias",
            "fixture-wire", "--entrypoint", "/usr/local/bin/python",
            command=("-u", "/fixture.py", "--fixture"),
        )
        docker("cp", str(Path(__file__).resolve()), f"{container}:/fixture.py")
        docker("start", container)
        wait_for("fixture", lambda: '{"kind": "ready"}' in docker("logs", container).stdout)
        return container

    def solver(self, lane, image, port):
        # Byparr's image health check navigates to a public URL; use its root
        # endpoint instead and disable the image health check entirely.
        geo = ("--env", "BROWSER_LOCALE=en-US", "--env", "BROWSER_TIMEZONE=UTC") if lane == "byparr" else ()
        container = self.new_container(
            f"solver-{lane}", image, "--no-healthcheck", "--network-alias", f"solver-{lane}",
            "--env", f"PORT={port}", *geo,
        )
        docker("start", container)
        return container

    def app(self, lane, image):
        volume = docker("volume", "create", "--label", self.label,
                        f"{self.prefix}-{lane}").stdout.strip()
        self.volumes.append(volume)
        env = {
            "WEB_UI_ENABLED": "false",
            "KCEF_ENABLED": "false",
            "UPDATE_INTERVAL": "0",
            "EXTENSION_STORES": "[]",
            "FLARESOLVERR_ENABLED": "false" if lane == "disabled" else "true",
            "FLARESOLVERR_URL": f"http://{RECORDER}/{lane}/",
            "FLARESOLVERR_TIMEOUT": str(TIMEOUT),
            "FLARESOLVERR_SESSION_NAME": SESSION,
            "FLARESOLVERR_SESSION_TTL": str(TTL),
            "FLARESOLVERR_RESPONSE_AS_FALLBACK": "true" if lane == "fallback" else "false",
        }
        options = [part for key, value in env.items() for part in ("--env", f"{key}={value}")]
        container = self.new_container(f"app-{lane}", image, "--mount",
                                       f"type=volume,source={volume},target=/config", *options)
        docker("start", container)
        wait_for(f"Suwayomi HTTP ({lane})", lambda: curl(container, "/api/v1/settings/about",
                                                         check=False).returncode == 0)
        return container

    def remove_container(self, container):
        docker("container", "rm", "--force", "--volumes", container)
        del self.containers[container]

    def diagnostics(self):
        for container, name in self.containers.items():
            result = docker("logs", "--tail", "35", container, check=False)
            print(f"--- {name} ---\n{result.stdout}{result.stderr}", file=sys.stderr)

    def cleanup(self):
        # Only exact IDs/names returned by the create commands in this run.
        operations = [("container", "rm", "--force", "--volumes", container)
                      for container in reversed(self.containers)]
        operations += [("volume", "rm", volume) for volume in self.volumes]
        if self.network:
            operations.append(("network", "rm", self.network))
        clean = True
        for args in operations:
            try:
                docker(*args)
            except (Failure, OSError, subprocess.TimeoutExpired) as exc:
                print(f"Cleanup failed: {exc}", file=sys.stderr)
                clean = False
        return clean


def curl(container, path, body=None, check=True):
    args = ("--header", "Content-Type: application/json", "--data-binary", "@-") if body else ()
    timeout = TIMEOUT + 12 if body else 2
    return docker("exec", "-i", container, "curl", "--disable", "--noproxy", "*", "--fail",
                  "--silent", "--show-error", "--max-time", str(timeout), *args,
                  f"http://127.0.0.1:4567{path}", body=body, check=check, timeout=timeout + 5)


def mutate(app, lane):
    body = json.dumps({
        "query": """mutation Add($input: AddExtensionStoreInput!) {
            addExtensionStore(input: $input) { extensionStore { name indexUrl } }
        }""",
        "variables": {"input": {"indexUrl": store_url(lane)}},
    })
    return json.loads(curl(app, "/api/graphql", body).stdout)


def verify(fixture, app_ip, solver_ip, lane, result):
    events = [json.loads(line) for line in docker("logs", fixture).stdout.splitlines()]
    require(not any(event["kind"] == "rejected-call" for event in events),
            "the recorder refused an unexpected solver request")
    origin = [event for event in events if event["kind"] == "origin" and event["lane"] == lane]
    calls = [event for event in events if event["kind"] == "call"
             and (event["lane"] == lane or event["body"].get("url") == store_url(lane))]
    require(origin and (origin[0]["peer"], origin[0]["status"], origin[0]["cookie"])
            == (app_ip, 503, ""), f"{lane}: missing initial JVM request and synthetic 503: {origin}")
    if lane == "disabled":
        errors = result.get("errors", [])
        require(any(error.get("path") == ["addExtensionStore"]
                    and "Cloudflare bypass currently disabled" in error["message"] for error in errors),
                f"disabled interceptor did not reject the synthetic response: {result}")
        require(len(origin) == 1 and not calls, f"disabled interceptor contacted a solver: {calls}")
        return

    expect = {"data": {"addExtensionStore": {"extensionStore": {
        "name": store_name(lane), "indexUrl": store_url(lane),
    }}}}
    require(result == expect, f"{lane}: mutation did not register the fixture store: {result}")
    wire = {"cmd": "request.get", "url": store_url(lane), "maxTimeout": TIMEOUT * 1000,
            "session": SESSION, "session_ttl_minutes": TTL, "returnOnlyCookies": lane != "fallback"}
    require(len(calls) == 1, f"{lane}: expected exactly one solver call: {calls}")
    call = calls[0]
    require((call["peer"], call["host"], call["path"]) == (app_ip, RECORDER, f"/{lane}/v1"),
            f"{lane}: unexpected client or configured solver URL: {call}")
    require({key: call["body"].get(key) for key in wire} == wire,
            f"{lane}: JVM did not serialize the configured solver options: {call}")

    responses = [event for event in events if event["kind"] == "response" and event["lane"] == lane]
    require(len(responses) == 1 and responses[0]["status"] == 200,
            f"{lane}: expected one successful solver API response: {responses}")
    response = responses[0]["body"]
    solution = response["solution"]
    require(response["status"] == "ok" and solution["status"] == 200
            and solution["url"] == store_url(lane), f"{lane}: wrong solver result: {response}")
    if lane == "fallback":
        require(response["version"] == "fixture-only" and len(origin) == 1,
                f"fallback did not use the synthetic solver's response body: {origin}")
        return

    require(response["version"] == SOLVERS[lane][1], f"{lane}: wrong solver version: {response}")
    message = {"flare": "Challenge not detected!", "byparr": "Success"}[lane]
    require(response["message"] == message, f"{lane}: unexpected browser result: {response}")
    require(any(f'{cookie["name"]}={cookie["value"]}' == COOKIE for cookie in solution["cookies"]),
            f"{lane}: solver did not return the fabricated fixture cookie: {solution}")
    require(len(origin) == 3 and [(event["peer"], event["status"]) for event in origin]
            == [(app_ip, 503), (solver_ip, 200), (app_ip, 200)],
            f"{lane}: expected an origin visit by the real solver and a JVM retry: {origin}")
    require(COOKIE in origin[-1]["cookie"].split("; ")
            and origin[1]["user_agent"] == origin[-1]["user_agent"] == solution["userAgent"],
            f"{lane}: JVM retry did not use the solver's cookie and browser user agent: {origin}")


def solver_ready(fixture, lane, port):
    # GET / alone; no redirects to docs or built-in browser health checks.
    probe = ("from http.client import HTTPConnection; import sys; "
             "c = HTTPConnection(sys.argv[1], int(sys.argv[2]), timeout=2); "
             "c.request('GET', '/'); sys.exit(c.getresponse().status not in (200, 301))")
    return docker("exec", fixture, "/usr/local/bin/python", "-c", probe, f"solver-{lane}",
                  str(port), check=False).returncode == 0


def on_terminate(_signum, _frame):
    raise KeyboardInterrupt


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("candidate_image", help="locally available tachi-docker candidate image")
    args = parser.parse_args()
    sandbox = Sandbox()
    signal.signal(signal.SIGTERM, on_terminate)
    ok = False
    try:
        # Resolve tags before creating resources, and run exactly those local IDs.
        images = (args.candidate_image, *(image for image, _, _ in SOLVERS.values()))
        ids = {image: docker("image", "inspect", "--format", "{{.Id}}", "--", image).stdout.strip()
               for image in images}
        sandbox.create_network()
        fixture = sandbox.fixture(ids[SOLVERS["flare"][0]])
        solvers = {lane: sandbox.solver(lane, ids[image], port)
                   for lane, (image, _, port) in SOLVERS.items()}
        for lane in LANES:
            app = sandbox.app(lane, ids[args.candidate_image])
            solver_ip = None
            if lane in SOLVERS:
                wait_for(f"{lane} solver API", lambda: solver_ready(fixture, lane, SOLVERS[lane][2]))
                solver_ip = sandbox.ip(solvers[lane])
            verify(fixture, sandbox.ip(app), solver_ip, lane, mutate(app, lane))
            sandbox.remove_container(app)
            if lane in SOLVERS:
                description = f"{SOLVERS[lane][0]} fetched the local fixture; the JVM registered its store"
            else:
                description = {
                    "disabled": "disabled interceptor rejected the fabricated response without calling a solver",
                    "fallback": "JVM consumed the synthetic solver's response body without retrying the origin",
                }[lane]
            print(f"PASS: {description}", flush=True)
        ok = True
    except (Failure, OSError, ValueError, KeyError, subprocess.TimeoutExpired, KeyboardInterrupt) as exc:
        print(f"FAIL: {exc or 'interrupted'}", file=sys.stderr)
        sandbox.diagnostics()
    finally:
        clean = sandbox.cleanup()
    return 0 if ok and clean else 1


if __name__ == "__main__":
    if sys.argv[1:] == ["--fixture"]:
        serve_fixture()
    else:
        sys.exit(main())
