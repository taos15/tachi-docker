#!/usr/bin/env node
// Usage: node tests/test-webview.cjs IMAGE (Node.js 22+, native Linux Docker).
// The image must already exist locally. Only disposable test data is mounted.
const assert = require('node:assert/strict');
const { execFile, spawnSync } = require('node:child_process');
const { randomUUID } = require('node:crypto');
const { setTimeout: sleep } = require('node:timers/promises');
const { promisify } = require('node:util');

const uid = '12345';
const gid = '12346';
const run = `tachi-webview-${randomUUID()}`;
const arch = { x64: 'amd64', arm64: 'arm64' }[process.arch];
const apiPort = '4567/tcp';
const aboutPath = '/api/v1/settings/about';
const title = 'WebView local fixture';
const fixturePath = '/webview-fixture';
const fixtureUrl = `http://127.0.0.1:18080${fixturePath}`;
const fixtureBody = `<!doctype html><meta charset="utf-8"><title>${title}</title>
<style>@keyframes paint { to { background: #297; } }
body { background: #469; color: white; animation: paint 1s infinite alternate; }</style>
<h1>${title}</h1>`;
const app = { id: null, name: '', volume: null, network: null };
const label = `io.tachi-docker.webview-test=${run}`;
const runAsync = promisify(execFile);
// No container should receive credentials from Docker's proxy configuration.
const noProxyEnv = ['HTTP_PROXY', 'HTTPS_PROXY', 'FTP_PROXY', 'ALL_PROXY', 'NO_PROXY']
    .flatMap((name) => [name, name.toLowerCase()])
    .flatMap((name) => ['--env', `${name}=${name.toUpperCase() === 'NO_PROXY' ? '*' : ''}`]);

function docker(...args) {
    const result = spawnSync('docker', args, { encoding: 'utf8', timeout: 30000 });
    if (result.error) throw result.error;
    if (result.status !== 0) throw new Error(`docker ${args[0]} failed: ${result.stderr.trim()}`);
    return result.stdout.trim();
}

function inspect(format) {
    return docker('container', 'inspect', '--format', format, app.id);
}

function state() {
    return JSON.parse(inspect('{{json .State}}'));
}

function diagnostic(...args) {
    spawnSync('docker', args, { stdio: ['ignore', process.stderr, process.stderr], timeout: 10000 });
}

function removeContainer() {
    if (app.id) {
        docker('container', 'rm', '--force', '--volumes', app.id);
        app.id = null;
    }
}

function cleanup() {
    removeContainer();
    if (app.volume) docker('volume', 'rm', app.volume);
    if (app.network) docker('network', 'rm', app.network);
    app.volume = app.network = null;
}

function createInternalNetwork(lane) {
    // Docker prints the network ID, but container inspect indexes by name.
    const name = `${run}-${lane}`;
    docker('network', 'create', '--internal', '--label', label, name);
    app.network = name;
}

async function awaitProbe(description, timeout, probe) {
    const deadline = performance.now() + timeout;
    do {
        const result = await probe();
        if (result) return result;
        await sleep(250);
    } while (performance.now() < deadline);
    throw new Error(`Timed out waiting for ${description}`);
}

async function ready() {
    let base;
    if (app.network) {
        // The host can reach an internal bridge container at its private IPv4
        // address; the container has no route to the download service.
        const networks = JSON.parse(inspect('{{json .NetworkSettings.Networks}}'));
        const address = networks[app.network]?.IPAddress;
        assert.match(address ?? '', /^\d+\.\d+\.\d+\.\d+$/, 'offline container has no private IPv4 address');
        base = `http://${address}:${apiPort.split('/')[0]}`;
    } else {
        // Docker can reassign its ephemeral port after each start.
        const bindings = JSON.parse(inspect('{{json .NetworkSettings.Ports}}'))[apiPort];
        assert.equal(bindings?.length, 1, 'expected one published Suwayomi port');
        assert.equal(bindings[0].HostIp, '127.0.0.1', 'Suwayomi is not published on host loopback only');
        base = `http://127.0.0.1:${bindings[0].HostPort}`;
    }
    const about = await awaitProbe('Suwayomi HTTP and Docker health', 120000, async () => {
        const status = state();
        assert(status.Running, `Suwayomi exited (${status.ExitCode}) before readiness`);
        if (status.Health?.Status !== 'healthy') return;
        const response = await fetch(base + aboutPath, { signal: AbortSignal.timeout(3000) });
        const data = await response.json();
        assert(response.ok && data.name === 'Suwayomi-Server' && data.version,
            `unexpected /about response: ${response.status} ${JSON.stringify(data)}`);
        return data;
    });
    console.log(`${app.name}: Suwayomi ${about.version} healthy at ${base}`);
    return base;
}

async function start(image, lane) {
    app.name = lane;
    const name = `${run}-${lane}`;
    const network = app.network ? ['--network', app.network] : ['--publish', '127.0.0.1::4567'];
    const kcef = lane === 'disabled' ? ['--env', 'KCEF_ENABLED=false'] : [];
    app.volume ??= docker('volume', 'create', '--label', label, name);
    app.id = docker('container', 'create', '--pull=never', '--name', name, '--label', label,
        ...network, ...noProxyEnv,
        '--mount', `type=volume,source=${app.volume},target=/config`,
        '--env', `PUID=${uid}`, '--env', `PGID=${gid}`, '--env', 'DATABASE_TYPE=H2',
        '--env', 'WEB_UI_ENABLED=false', '--env', 'UPDATE_INTERVAL=0', '--env', 'EXTENSION_STORES=[]',
        ...kcef, image);
    docker('container', 'start', app.id);
    return ready();
}

function dataRoot() {
    const dir = docker('exec', app.id, 'cat', '/run/tachidesk/data-root');
    assert(dir.startsWith('/config/'), `unexpected persistent data root: ${dir}`);
    return dir;
}

function logsSinceStart(since) {
    return runAsync('docker', ['logs', '--since', since, app.id], { timeout: 10000 })
        .then(({ stdout, stderr }) => stdout + stderr);
}

function checkNoDownload() {
    docker('exec', app.id, 'sh', '-ec', `
        if [ -e "$1" ] || [ -L "$1" ]; then
            printf 'Disabled KCEF created %s\\n' "$1" >&2
            exit 1
        fi
    `,
        'sh', `${dataRoot()}/bin/kcef`);
}

async function waitForCef(firstBoot) {
    const since = state().StartedAt;
    // Suwayomi can become healthy while downloading and extracting the native
    // bundle. Open the WebSocket only after CEF can accept requests.
    const logs = await awaitProbe('upstream CEF installation readiness', firstBoot ? 300000 : 45000, async () => {
        const status = state();
        assert(status.Running, 'container exited waiting for CEF');
        assert.equal(status.StartedAt, since, 'container restarted while waiting for CEF');
        const output = await logsSinceStart(since);
        if (output.includes('Failed to set up CEF')) throw new Error('upstream failed to set up CEF');
        return output.includes('CEF will start once a webview needs it') && output;
    });
    if (firstBoot) {
        assert(logs.includes('Downloaded CEF successfully!'), 'fresh volume did not download CEF');
    } else {
        assert(!/Downloading CEF|Downloaded CEF/.test(logs), 'restart downloaded CEF instead of reusing it');
    }
}

function cefInstallation() {
    const dir = `${dataRoot()}/bin/kcef`;
    const identity = docker('exec', app.id, 's6-setuidgid', 'abc', 'sh', '-ec', `
        [ "$(realpath -e -- "$1")" = "$1" ]
        [ -x "$1/jcef_helper" ]
        for file in release libcef.so libjcef.so jcef_helper; do
            [ -f "$1/$file" ] && [ ! -L "$1/$file" ] && [ -s "$1/$file" ]
            [ "$(stat -c '%u:%g' "$1/$file")" = "$2" ]
        done
        grep -E '^(OS_ARCH|JCEF_VERSION_DETAILED)=' "$1/release"
        stat -c '%n %d:%i %s %y %z' "$1/release" "$1/libcef.so" "$1/libjcef.so" "$1/jcef_helper"
    `, 'sh', dir, `${uid}:${gid}`);
    const expectedArch = arch === 'arm64' ? 'aarch64' : 'x86_64';
    assert(identity.split('\n').includes(`OS_ARCH="${expectedArch}"`), `wrong CEF architecture: ${identity}`);
    assert.match(identity, /^JCEF_VERSION_DETAILED=.+/m, 'missing upstream JCEF release version');
    return { dir, identity };
}

function checkProcesses(enabled) {
    const pid = docker('exec', app.id, 's6-svstat', '-o', 'pid', '/run/service/svc-tachidesk');
    assert.match(pid, /^[1-9]\d*$/, 's6 has no running Suwayomi service PID');
    const list = docker('exec', app.id, 'ps', '-eo', 'pid=,uid=,gid=,comm=');
    const processes = list.split('\n').map((line) => line.trim().split(/\s+/));
    assert.deepEqual(processes.find(([id]) => id === pid), [pid, uid, gid, 'java'],
        `s6 service is not Java running as ${uid}:${gid}\n${list}`);
    const maps = docker('exec', app.id, 's6-setuidgid', 'abc', 'cat', `/proc/${pid}/maps`);
    const display = docker('exec', app.id, 's6-svstat', '-o', 'pid', '/run/service/svc-tachidesk-xvfb');
    assert.deepEqual(processes.find(([id]) => id === display), [display, uid, gid, 'Xvfb'],
        `Xvfb is not supervised or running as ${uid}:${gid}\n${list}`);
    const browser = processes.filter(([, , , cmd]) => /^(jcef_helper|cef_server|chrome|chromium)/.test(cmd));
    if (!enabled) {
        assert.equal(browser.length, 0, `disabled KCEF started a browser\n${list}`);
        assert.doesNotMatch(maps, /\/(?:libcef|libjcef)\.so\b/, 'disabled JVM mapped a CEF native library');
    } else {
        assert(browser.length > 0, `expected CEF helper processes\n${list}`);
        assert(browser.every(([, u, g]) => u === uid && g === gid),
            `CEF helper is not running as ${uid}:${gid}\n${list}`);
        assert(maps.includes(`${dataRoot()}/bin/kcef/libcef.so`), 'enabled JVM did not map downloaded libcef');
    }
}

async function startFixture() {
    // Serve only inside the disposable app's network namespace, using tools
    // already in the image. The browser never needs to reach an external site.
    const serve = `
        IFS= read -r request || exit 0
        cr=$(printf '\\r')
        while IFS= read -r header && [ "$header" != "$cr" ]; do :; done
        case "$request" in
            "GET $1 HTTP/"*)
                printf 'HTTP/1.1 200 OK\\r\\nContent-Type: text/html; charset=utf-8\\r\\nContent-Length: %s\\r\\nConnection: close\\r\\n\\r\\n%s' "$3" "$2" ;;
            *)  printf 'HTTP/1.1 404 Not Found\\r\\nContent-Length: 0\\r\\nConnection: close\\r\\n\\r\\n' ;;
        esac`;
    docker('exec', '--detach', '--user', `${uid}:${gid}`, app.id, 's6-tcpserver',
        '127.0.0.1', '18080', 'sh', '-ec', serve, 'sh', fixturePath, fixtureBody,
        String(Buffer.byteLength(fixtureBody)));
    await awaitProbe('the container-local HTML fixture', 5000, () => {
        const result = spawnSync('docker', ['exec', app.id, 'curl', '--disable', '--noproxy', '*',
            '--fail', '--silent', '--max-time', '2', fixtureUrl], { encoding: 'utf8', timeout: 5000 });
        if (result.error) throw result.error;
        return result.status === 0 && result.stdout === fixtureBody;
    });
}

async function graphql(base, query, variables) {
    const response = await fetch(`${base}/api/graphql`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ query, variables }), signal: AbortSignal.timeout(5000),
    });
    const result = await response.json();
    assert(response.ok && !result.errors && result.data,
        `GraphQL returned ${response.status}: ${JSON.stringify(result)}`);
    return result.data;
}

async function stop() {
    const since = state().StartedAt;
    const start = performance.now();
    await runAsync('docker', ['container', 'stop', '--timeout', '20', app.id], { timeout: 30000 });
    const { Running, ExitCode, OOMKilled } = state();
    assert.deepEqual({ Running, ExitCode, OOMKilled }, { Running: false, ExitCode: 0, OOMKilled: false });
    const logs = await logsSinceStart(since);
    assert.match(logs, /Javalin has stopped/, 'missing graceful HTTP shutdown');
    console.log(`${app.name}: stopped cleanly in ${((performance.now() - start) / 1000).toFixed(2)}s`);
    return logs;
}

async function stopDuringWebview(base) {
    const url = new URL('/api/v1/webview', base);
    url.protocol = 'ws:';
    const socket = new WebSocket(url);
    socket.binaryType = 'arraybuffer';
    const send = (type, fields) => socket.send(JSON.stringify({ type, ...fields }));
    let requested = false, loaded = false, frameBytes = 0, closeCode, failure;
    let lastMessage = 'none';
    socket.onopen = () => send('ping');
    socket.onclose = ({ code }) => { closeCode = code; };
    socket.onerror = ({ message }) => { failure = new Error(message ?? 'WebSocket error'); };
    socket.onmessage = ({ data }) => {
        try {
            if (typeof data !== 'string') {
                const jpeg = new Uint8Array(data);
                if (loaded && jpeg.length > 4 && jpeg[0] === 0xff && jpeg[1] === 0xd8 &&
                    jpeg.at(-2) === 0xff && jpeg.at(-1) === 0xd9) frameBytes = jpeg.length;
                send('frameReceived');
                return;
            }
            lastMessage = data.slice(0, 300);
            const message = JSON.parse(data);
            if (message.type === 'pong' && !requested) {
                requested = true;
                send('loadUrl', { url: fixtureUrl, width: 800, height: 600 });
            } else if (message.type === 'load' && message.url === fixtureUrl) {
                assert.equal(message.status, 200, 'local fixture navigation did not return 200');
                assert.equal(message.title, title, 'browser did not load the local fixture HTML');
                loaded = true;
            }
        } catch (error) { failure = error; }
    };

    try {
        await awaitProbe('WebView fixture load and a subsequent JPEG frame', 45000, () => {
            if (failure) throw failure;
            assert.equal(closeCode, undefined, `WebView closed before the test stop (code ${closeCode})`);
            return loaded && frameBytes > 0;
        });
        console.log(`${app.name}: local fixture loaded (HTTP 200), received ${frameBytes}-byte JPEG frame`);
        checkProcesses(true);
        assert.equal(socket.readyState, WebSocket.OPEN, 'browser session closed before stop');
        // Do not close the session from the client: s6 must stop an active WebView.
        await stop();
        await awaitProbe('WebSocket closure after container shutdown', 5000, () => closeCode !== undefined);
        console.log(`Active WebView stopped with the container (WebSocket close code ${closeCode})`);
    } catch (error) {
        throw new Error(`${error.message}; WebView loaded=${loaded}, JPEG bytes=${frameBytes}, last event=${lastMessage}`);
    } finally {
        if (socket.readyState < WebSocket.CLOSING) socket.close();
    }
}

async function checkReuse(base, category, installation) {
    const result = await graphql(base, '{ categories { nodes { name } } }');
    assert(result.categories.nodes.some(({ name }) => name === category), 'persisted H2 category is missing');
    await waitForCef(false);
    assert.deepEqual(cefInstallation(), installation, 'original CEF installation was replaced');
    await startFixture();
    await stopDuringWebview(base);
}

async function main() {
    assert(process.argv.length === 3, 'Usage: node tests/test-webview.cjs IMAGE');
    assert(process.platform === 'linux' && Number(process.versions.node.split('.')[0]) >= 22,
        'Native Linux and Node.js 22+ are required');
    assert(process.env.NODE_USE_ENV_PROXY !== '1' && !process.execArgv.includes('--use-env-proxy') &&
        !process.env.NODE_OPTIONS?.includes('--use-env-proxy'),
        'Run without Node.js environment proxy support: fixture HTTP and WebSocket traffic must stay local');
    assert(arch, `unsupported host architecture: ${process.arch}`);
    assert.equal(docker('version', '--format', '{{.Server.Os}}/{{.Server.Arch}}'), `linux/${arch}`,
        'Docker daemon architecture does not match the test host');
    const [platform, image] = docker('image', 'inspect', '--format', '{{.Os}}/{{.Architecture}} {{.Id}}',
        '--', process.argv[2]).split(' ');
    assert.equal(platform, `linux/${arch}`, 'WebView validation requires a native image, not emulation');

    createInternalNetwork('disabled');
    await start(image, 'disabled');
    checkProcesses(false);
    checkNoDownload();
    assert.doesNotMatch(await stop(), /Downloading CEF|Downloaded CEF/, 'disabled KCEF attempted to download CEF');
    cleanup();
    console.log('PASS: disabled KCEF keeps supervised Xvfb ready but downloads and starts no browser');

    const base = await start(image, 'default');
    const category = `h2-${run}`;
    const created = await graphql(base,
        'mutation ($name: String!) { createCategory(input: {name: $name}) { category { name } } }',
        { name: category });
    assert.equal(created.createCategory.category.name, category);
    await waitForCef(true);
    const installation = cefInstallation();
    console.log(`KCEF downloaded native ${arch} binaries to ${installation.dir}`);
    await startFixture();
    await stopDuringWebview(base);

    docker('container', 'start', app.id);
    app.name = 'restart';
    await checkReuse(await ready(), category, installation);
    console.log('PASS: active WebView shuts down cleanly; H2 and downloaded CEF persist across restart');

    removeContainer();
    createInternalNetwork('offline');
    await checkReuse(await start(image, 'offline'), category, installation);
    console.log('PASS: a replacement container renders without egress using the same persistent H2 and CEF files');
}

for (const [signal, code] of [['SIGINT', 130], ['SIGTERM', 143]]) {
    process.once(signal, () => {
        try { cleanup(); } catch (error) { console.error(`Cleanup failed: ${error.message}`); }
        process.exit(code);
    });
}

main().catch((error) => {
    console.error(`FAIL${app.name ? ` (${app.name})` : ''}: ${error.message}`);
    if (app.id) {
        diagnostic('container', 'inspect', '--format', '{{json .State}}', app.id);
        diagnostic('logs', '--tail', '80', app.id);
    }
    process.exitCode = 1;
}).finally(() => {
    try { cleanup(); } catch (error) {
        console.error(`Cleanup failed: ${error.message}`);
        process.exitCode = 1;
    }
});
