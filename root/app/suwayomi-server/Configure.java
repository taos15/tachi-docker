/* This Source Code Form is subject to the terms of the Mozilla Public
 * License, v. 2.0. If a copy of the MPL was not distributed with this
 * file, You can obtain one at https://mozilla.org/MPL/2.0/. */

import com.typesafe.config.*;
import com.typesafe.config.parser.ConfigDocument;
import com.typesafe.config.parser.ConfigDocumentFactory;

import java.io.File;
import java.io.IOException;
import java.io.InputStream;
import java.math.BigDecimal;
import java.net.URL;
import java.nio.ByteBuffer;
import java.nio.channels.FileChannel;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.NoSuchFileException;
import java.nio.file.Path;
import java.nio.file.attribute.FileAttribute;
import java.nio.file.attribute.PosixFilePermission;
import java.nio.file.attribute.PosixFilePermissions;
import java.time.Duration;
import java.util.*;
import java.util.concurrent.*;
import java.util.regex.Pattern;

import static java.nio.file.LinkOption.NOFOLLOW_LINKS;
import static java.nio.file.StandardCopyOption.ATOMIC_MOVE;
import static java.nio.file.StandardCopyOption.REPLACE_EXISTING;
import static java.nio.file.StandardOpenOption.*;

class Configure {
    private static final String REFERENCE = "server-reference.conf";
    private static final int CONFIG_LIMIT = 2 * 1024 * 1024;
    private static final int VALUE_LIMIT = 128 * 1024;
    private static final int PRIVATE = 0600;
    private static final FileAttribute<Set<PosixFilePermission>> PRIVATE_MODE =
            PosixFilePermissions.asFileAttribute(PosixFilePermissions.fromString("rw-------"));
    private static final ConfigRenderOptions RENDER = ConfigRenderOptions.concise();
    private static final ConfigParseOptions REQUIRED = ConfigParseOptions.defaults().setAllowMissing(false);
    private static final String EDIT_GUIDANCE = " Review conflicting HOCON assignments and includes, or set the values in server.conf and remove the corresponding environment overrides.";
    private static final Pattern INTEGER = Pattern.compile("[+-]?[0-9]+");
    // BigDecimal checks the grammar; restrict input length and alphabet here.
    private static final Pattern DECIMAL_INPUT = Pattern.compile("[0-9eE+.-]{1,128}");
    private static final Pattern LOG_SIZE = Pattern.compile("([0-9]+)(kb|KB|mb|MB|gb|GB)?");
    private static final Pattern TIME = Pattern.compile("(?:[01]?[0-9]|2[0-3]):[0-5][0-9]");
    // Suwayomi uses Kotlin Duration.parse, not the different HOCON duration grammar.
    private static final Pattern DURATION_COMPONENT = Pattern.compile("([0-9]+(?:\\.[0-9]+)?)(d|h|ms|us|ns|m|s)");
    private static final List<String> DURATION_UNITS = List.of("d", "h", "m", "s", "ms", "us", "ns");
    // Suwayomi's config migration copies these old keys over their replacements.
    // Suppress only migrations that would clobber an explicit environment override.
    private static final Map<String, String> SUPERSEDED = Map.of(
            "server.authMode", "server.basicAuthEnabled",
            "server.authUsername", "server.basicAuthUsername",
            "server.authPassword", "server.basicAuthPassword",
            "server.extensionStores", "server.extensionRepos");

    private record Row(String name, String path, String type, String rule, String secretFile) {
        boolean alias() { return type.startsWith("legacy-"); }
    }

    private record Plan(Path path, Snapshot previous, Path candidate, boolean tighten) { }

    // Only deliberately constructed, value-free diagnoses are ever reported.
    private static final class Failure extends RuntimeException {
        Failure(String message) { super(message); }
    }

    public static void main(String[] args) {
        if (args.length != 2) {
            System.err.println("configure: Expected the selected data directory and the environment mapping file.");
            System.exit(1);
        }
        System.setProperty("sun.net.client.defaultConnectTimeout", "3000");
        System.setProperty("sun.net.client.defaultReadTimeout", "3000");
        // Only the main thread can publish server.conf. A daemon worker bounds
        // validation even if an include or filesystem does not honor timeouts.
        var worker = Executors.newSingleThreadExecutor(task -> {
            var thread = new Thread(task, "config-validation");
            thread.setDaemon(true);
            return thread;
        });
        try (var staged = new Staging()) {
            Plan plan = worker.submit(() -> prepare(Path.of(args[0]), Path.of(args[1]), staged)).get(20, TimeUnit.SECONDS);
            commit(plan);
        } catch (TimeoutException e) {
            fail("Configuration validation timed out.");
        } catch (ExecutionException e) {
            fail(e.getCause() instanceof Failure known ? known.getMessage() : "Cannot read or validate server.conf and its includes.");
        } catch (Failure e) {
            fail(e.getMessage());
        } catch (IOException | RuntimeException | InterruptedException e) {
            fail("Cannot update server.conf safely. Check ownership, permissions and support for atomic replacement in the data directory.");
        } finally {
            worker.shutdownNow();
        }
    }

    private static void fail(String message) {
        System.err.println("configure: " + message);
        System.exit(1);
    }

    private static Plan prepare(Path root, Path mapping, Staging staged) throws IOException {
        root = root.toAbsolutePath().normalize();
        Path path = root.resolve("server.conf");
        var values = overrides(readMapping(mapping));
        Snapshot old = Snapshot.read(path);
        if (old != null && !old.regular() && !old.symlink()) {
            throw new Failure("server.conf must be a regular file or a symlink to a regular file.");
        }
        if (old != null && old.symlink() && !values.isEmpty()) {
            throw new Failure("Cannot apply environment overrides to a symlinked server.conf. Back it up and place a regular file at server.conf, or remove the overrides.");
        }
        var defaults = ConfigFactory.parseResources("compat-reference.conf", REQUIRED)
                .withFallback(ConfigFactory.parseResources(REFERENCE, REQUIRED));
        boolean tighten = old != null && old.regular() && (old.mode() & 07777 & ~PRIVATE) != 0;
        if (old != null && values.isEmpty()) {
            // Validation alone uses the same decoding as Suwayomi. In
            // particular, an older comment need not round-trip as UTF-8.
            if (!Files.isRegularFile(path) || Files.size(path) > CONFIG_LIMIT) {
                throw new Failure("server.conf must resolve to a regular file within the configuration size limit.");
            }
            validate(path, defaults);
            return new Plan(path, old, null, tighten);
        }
        String original;
        try {
            original = old == null ? reference() : readRegular(path, CONFIG_LIMIT);
        } catch (IOException e) {
            throw new Failure("Cannot read server.conf as a regular UTF-8 file within the configuration size limit.");
        }
        if (old == null) {
            values.put("server.initialOpenInBrowserEnabled", ConfigValueFactory.fromAnyRef(false));
            values.put("server.systemTrayEnabled", ConfigValueFactory.fromAnyRef(false));
        }
        var settings = new LinkedHashMap<>(values);
        for (String key : values.keySet()) {
            String obsolete = SUPERSEDED.get(key);
            if (obsolete != null) settings.put(obsolete, ConfigValueFactory.fromAnyRef(null));
        }

        String edited;
        try {
            ConfigDocument doc = ConfigDocumentFactory.parseString(original);
            if (doc.render().equals(original)) {
                for (var setting : settings.entrySet()) {
                    doc = doc.withValue(setting.getKey(), setting.getValue());
                }
                edited = doc.render();
            } else if (old != null) {
                edited = appendOverrides(path, defaults, original, doc, settings);
            } else {
                throw new Failure("Cannot edit server.conf without changing its existing syntax." + EDIT_GUIDANCE);
            }
        } catch (ConfigException | StackOverflowError e) {
            throw new Failure("Cannot edit server.conf. Check HOCON syntax and substitutions." + EDIT_GUIDANCE);
        }

        boolean changed = old == null || !original.equals(edited);
        if (changed && old != null && old.links() != 1) {
            throw new Failure("Cannot update a hard-linked server.conf. Back it up and place an independent regular file at server.conf.");
        }
        Path candidate = changed ? stage(path.getParent(), edited, staged) : path;
        Config effective = validate(candidate, defaults);
        if (settings.entrySet().stream().anyMatch(setting -> !matches(effective, setting.getKey(), setting.getValue()))) {
            throw new Failure("Cannot apply every environment override to server.conf." + EDIT_GUIDANCE);
        }
        return new Plan(path, old, changed ? candidate : null, tighten);
    }

    private static Path stage(Path directory, String contents, Staging staged) throws IOException {
        byte[] bytes = contents.getBytes(StandardCharsets.UTF_8);
        if (bytes.length > CONFIG_LIMIT) throw new Failure("server.conf is larger than the configuration size limit.");
        Path candidate = staged.file(directory);
        try (var output = FileChannel.open(candidate, WRITE, TRUNCATE_EXISTING, NOFOLLOW_LINKS)) {
            var buffer = ByteBuffer.wrap(bytes);
            while (buffer.hasRemaining()) output.write(buffer);
        }
        return candidate;
    }

    private static Config validate(Path path, Config defaults) {
        try {
            return resolveFile(path, defaults);
        } catch (ConfigException | StackOverflowError e) {
            throw new Failure("Cannot parse or resolve server.conf and its includes. Check HOCON syntax and substitutions.");
        }
    }

    private static Config resolveFile(Path path, Config defaults) {
        // Parse in the original directory so the bundled parser retains the
        // same relative, explicit, URL and classpath include semantics as Suwayomi.
        Config user = ConfigFactory.parseFile(path.toFile(), REQUIRED);
        // The Android compatibility root overrides user config; other installed
        // defaults are fallbacks. Resolve the combined document like Suwayomi.
        Config base = ConfigFactory.parseMap(Map.of("androidcompat.rootDir", path.getParent().resolve("android-compat").toString()));
        return base.withFallback(user).withFallback(defaults).resolve();
    }

    private static boolean matches(Config config, String path, ConfigValue expected) {
        return expected.valueType() == ConfigValueType.NULL ? !config.hasPath(path)
                : config.hasPath(path) && expected.equals(config.getValue(path));
    }

    private static String appendOverrides(Path path, Config defaults, String original, ConfigDocument doc,
                                          Map<String, ConfigValue> settings) {
        // The bundled ConfigDocument renderer does not round-trip some include directives.
        // Keep the source intact and append only assignments that still need applying.
        var pending = new LinkedHashMap<>(settings);
        try {
            Config current = resolveFile(path, defaults);
            pending.entrySet().removeIf(setting -> matches(current, setting.getKey(), setting.getValue()));
        } catch (ConfigException.UnresolvedSubstitution ignored) {
            // The candidate may repair a substitution in the original.
        }
        if (pending.isEmpty()) return original;
        for (String key : pending.keySet()) {
            if (key.endsWith("Password") && doc.hasPath(key)) {
                throw new Failure("Cannot replace an inline password while preserving include directives. Remove the old password assignment from server.conf before retrying.");
            }
        }
        return appendAssignments(original, pending);
    }

    private static String appendAssignments(String text, Map<String, ConfigValue> settings) {
        var late = new StringBuilder("\n");
        for (var entry : settings.entrySet()) {
            String key = entry.getKey();
            ConfigValue value = entry.getValue();
            // HOCON objects merge across repeated assignments. A scalar barrier
            // lets an explicit object override replace, rather than merge with, an include.
            if (value.valueType() == ConfigValueType.OBJECT) late.append(key).append(" = null\n");
            late.append(key).append(" = ").append(value.render(RENDER)).append('\n');
        }
        int closing = rootClosingBrace(text);
        return text.substring(0, closing) + late + text.substring(closing);
    }

    // Find the last non-comment token only when the root has explicit braces.
    // No values or assignments are inferred here; Typesafe parses the result.
    private static int rootClosingBrace(String text) {
        int first = -1;
        int last = -1;
        for (int i = 0; i < text.length(); i++) {
            char c = text.charAt(i);
            if (Character.isWhitespace(c) || Character.isSpaceChar(c) || c == '\ufeff') continue;
            if (c == '#' || text.startsWith("//", i)) {
                while (i + 1 < text.length() && text.charAt(i + 1) != '\n') i++;
                continue;
            }
            if (first == -1) {
                if (c != '{') return text.length();
                first = i;
            }
            if (text.startsWith("\"\"\"", i)) {
                int end = text.indexOf("\"\"\"", i + 3);
                if (end < 0) break;
                i = end + 2;
                while (i + 1 < text.length() && text.charAt(i + 1) == '"') i++;
            } else if (c == '"') {
                while (++i < text.length() && text.charAt(i) != '"') {
                    if (text.charAt(i) == '\\') i++;
                }
            }
            last = i;
        }
        if (first == -1) return text.length();
        if (last <= first || last >= text.length() || text.charAt(last) != '}') {
            throw new Failure("Cannot add late assignments to server.conf.");
        }
        return last;
    }

    private static List<Row> readMapping(Path path) throws IOException {
        var rows = new ArrayList<Row>();
        for (String line : Files.readAllLines(path)) {
            if (line.isBlank() || line.startsWith("#")) continue;
            String[] fields = line.split("\t", -1);
            if (fields.length != 5) throw mappingError();
            rows.add(new Row(fields[0], fields[1], fields[2], fields[3], fields[4]));
        }
        if (rows.isEmpty()) throw mappingError();
        return rows;
    }

    private static Failure mappingError() {
        return new Failure("Invalid installed environment mapping.");
    }

    private static Map<String, ConfigValue> overrides(List<Row> rows) {
        var modern = new LinkedHashMap<String, ConfigValue>();
        var legacy = new LinkedHashMap<String, ConfigValue>();
        for (Row row : rows) {
            if (row.type().equals("timezone")) continue; // LinuxServer configures TZ.
            String secretPath = row.secretFile().equals("-") ? null : nonempty(System.getenv(row.secretFile()));
            String value = nonempty(System.getenv(row.name()));
            if (row.type().equals("deprecated")) {
                if (value != null) System.err.println("configure: Ignoring deprecated " + row.name() + " (settings are per user).");
                if (secretPath != null) System.err.println("configure: Ignoring deprecated " + row.secretFile() + " (settings are per user).");
                continue;
            }
            if (secretPath != null) {
                try {
                    String file = readRegular(Path.of(secretPath), VALUE_LIMIT);
                    int end = file.length();
                    while (end > 0 && file.charAt(end - 1) == '\n') end--;
                    value = nonempty(file.substring(0, end));
                    if (value == null) System.err.println("configure: Ignoring empty " + row.secretFile() + ".");
                } catch (IOException | RuntimeException e) {
                    throw new Failure("Cannot read " + row.secretFile() + ": supply a readable regular UTF-8 file within the size limit.");
                }
            }
            if (value == null) continue;
            try {
                // Environment strings cannot contain NUL. A secret file can,
                // but its byte length was already checked before UTF-8 decoding.
                require(secretPath == null ? value.getBytes(StandardCharsets.UTF_8).length <= VALUE_LIMIT
                        : value.indexOf('\0') < 0);
                ConfigValue parsed = typed(row, value);
                if (parsed != null) (row.alias() ? legacy : modern).put(row.path(), parsed);
            } catch (RuntimeException | StackOverflowError e) {
                throw new Failure("Invalid " + row.name() + " (expected " + row.type() + (row.rule().equals("-") ? "" : "; rule " + row.rule()) + ").");
            }
        }
        legacy.forEach(modern::putIfAbsent);
        return modern;
    }

    private static String nonempty(String value) { return value == null || value.isEmpty() ? null : value; }

    private static ConfigValue typed(Row row, String raw) {
        String rule = row.rule();
        return switch (row.type()) {
            case "string", "legacy-string" -> {
                switch (rule) {
                    case "ipv4" -> {
                        String[] octets = raw.split("\\.", -1);
                        require(octets.length == 4);
                        for (String octet : octets) require(octet.matches("0|[1-9][0-9]{0,2}") && Integer.parseInt(octet) <= 255);
                    }
                    case "duration" -> validateDuration(raw);
                    case "logsize" -> validateLogSize(raw);
                    case "time" -> require(TIME.matcher(raw).matches());
                    case "socksport" -> {
                        int port = Integer.parseInt(raw.trim());
                        require(port >= 1 && port <= 65535);
                    }
                    default -> { }
                }
                yield ConfigValueFactory.fromAnyRef(raw);
            }
            case "bool", "legacy-mode" -> {
                require(raw.equals("true") || raw.equals("false"));
                yield row.type().equals("legacy-mode") ? (raw.equals("true") ? ConfigValueFactory.fromAnyRef("BASIC_AUTH") : null)
                        : ConfigValueFactory.fromAnyRef(Boolean.valueOf(raw));
            }
            case "int" -> {
                require(raw.length() <= 32 && INTEGER.matcher(raw).matches());
                int number = Integer.parseInt(raw);
                checkRange(BigDecimal.valueOf(number), rule);
                yield ConfigValueFactory.fromAnyRef(number);
            }
            case "decimal" -> {
                require(DECIMAL_INPUT.matcher(raw).matches());
                var exact = new BigDecimal(raw);
                double number = exact.doubleValue();
                require(Double.isFinite(number) && (number != 0 || exact.signum() == 0));
                checkRange(exact, rule);
                yield ConfigValueFactory.fromAnyRef(number);
            }
            case "enum" -> {
                String canonical = raw.toUpperCase(Locale.ROOT);
                require(Arrays.asList(rule.split(",")).contains(canonical));
                yield ConfigValueFactory.fromAnyRef(canonical);
            }
            case "array", "object" -> structured(row, raw);
            default -> throw mappingError();
        };
    }

    private static void require(boolean valid) {
        if (!valid) throw new IllegalArgumentException();
    }

    private static void checkRange(BigDecimal number, String rule) {
        if (rule.equals("-")) return;
        if (rule.startsWith("0|")) {
            if (number.signum() == 0) return;
            rule = rule.substring(2);
        }
        String[] endpoints = rule.split(":");
        require(number.compareTo(new BigDecimal(endpoints[0])) >= 0);
        require(endpoints[1].equals("*") || number.compareTo(new BigDecimal(endpoints[1])) <= 0);
    }

    private static void validateDuration(String value) {
        require(value.length() <= 128);
        if (value.equals("Infinity") || value.equals("+Infinity")) return;
        String text = value.startsWith("+") ? value.substring(1) : value;
        if (text.startsWith("P")) {
            // Kotlin supports the ISO day/hour/minute/second spelling as well.
            require(!text.contains("-") && !text.contains(",") && !Duration.parse(text).isNegative());
            return;
        }
        if (value.startsWith("+(") && text.endsWith(")")) text = text.substring(1, text.length() - 1);
        var matcher = DURATION_COMPONENT.matcher(text);
        int position = 0;
        int previous = -1;
        boolean fractional = false;
        while (matcher.find()) {
            require(text.substring(position, matcher.start()).chars().allMatch(c -> c == ' '));
            int unit = DURATION_UNITS.indexOf(matcher.group(2));
            require(unit > previous && !fractional);
            fractional = matcher.group(1).contains(".");
            previous = unit;
            position = matcher.end();
        }
        require(previous >= 0 && position == text.length() && Character.isDigit(text.charAt(0)));
    }

    private static void validateLogSize(String value) {
        var matcher = LOG_SIZE.matcher(value);
        require(matcher.matches());
        String unit = matcher.group(2);
        int scale = unit == null ? 0 : switch (unit.toLowerCase(Locale.ROOT)) {
            case "kb" -> 10;
            case "mb" -> 20;
            default -> 30;
        };
        Math.multiplyExact(Long.parseLong(matcher.group(1)), 1L << scale);
    }

    private static ConfigValue structured(Row row, String raw) {
        // The document API consumes exactly one value, not a configuration
        // fragment capable of setting arbitrary keys outside the mapped path.
        String text = ConfigDocumentFactory.parseString("value = null").withValueText("value", raw.strip()).render();
        ConfigValue value = ConfigFactory.parseString(text, ConfigParseOptions.defaults().setIncluder(new RejectIncludes()))
                .resolve(ConfigResolveOptions.noSystem()).getValue("value");
        if (row.type().equals("array")) {
            require(value instanceof ConfigList);
            if (row.rule().equals("stores")) {
                for (ConfigValue item : (ConfigList) value) require(!stringValue(item).isEmpty());
            }
        } else {
            require(value instanceof ConfigObject);
            if (row.rule().equals("conversions")) {
                for (ConfigValue entry : ((ConfigObject) value).values()) {
                    require(entry instanceof ConfigObject);
                    var conversion = (ConfigObject) entry;
                    require(!stringValue(conversion.get("target")).isEmpty());
                    ConfigValue compression = conversion.get("compressionLevel");
                    if (present(compression)) {
                        require(compression.valueType() == ConfigValueType.NUMBER);
                        double level = ((Number) compression.unwrapped()).doubleValue();
                        require(level >= 0 && level <= 1);
                    }
                    for (String timeout : List.of("callTimeout", "connectTimeout")) {
                        if (present(conversion.get(timeout))) validateDuration(stringValue(conversion.get(timeout)));
                    }
                    var headers = conversion.get("headers");
                    if (present(headers)) {
                        require(headers instanceof ConfigObject);
                        for (var header : ((ConfigObject) headers).values()) stringValue(header);
                    }
                }
            }
        }
        return value;
    }

    private static boolean present(ConfigValue value) {
        return value != null && value.valueType() != ConfigValueType.NULL;
    }

    private static String stringValue(ConfigValue value) {
        require(value != null && value.valueType() == ConfigValueType.STRING);
        return (String) value.unwrapped();
    }

    private static String reference() throws IOException {
        try (InputStream input = Configure.class.getResourceAsStream("/" + REFERENCE)) {
            if (input == null) throw new Failure("The installed server JAR is missing server-reference.conf.");
            return readUtf8(input, CONFIG_LIMIT);
        }
    }

    private static String readRegular(Path path, int limit) throws IOException {
        path = path.toRealPath();
        if (!Files.isRegularFile(path, NOFOLLOW_LINKS)) throw new IOException();
        try (InputStream input = Files.newInputStream(path, NOFOLLOW_LINKS)) {
            return readUtf8(input, limit);
        }
    }

    private static String readUtf8(InputStream input, int limit) throws IOException {
        byte[] contents = input.readNBytes(limit + 1);
        if (contents.length > limit) throw new IOException();
        return StandardCharsets.UTF_8.newDecoder().decode(ByteBuffer.wrap(contents)).toString();
    }

    private record Snapshot(Map<String, Object> stat) {
        static Snapshot read(Path path) throws IOException {
            try {
                return new Snapshot(Files.readAttributes(path, "unix:mode,nlink,fileKey,size,lastModifiedTime,uid,gid", NOFOLLOW_LINKS));
            } catch (NoSuchFileException e) {
                return null;
            }
        }
        int mode() { return (Integer) stat.get("mode"); }
        int links() { return (Integer) stat.get("nlink"); }
        int uid() { return (Integer) stat.get("uid"); }
        int gid() { return (Integer) stat.get("gid"); }
        boolean regular() { return (mode() & 0170000) == 0100000; }
        boolean symlink() { return (mode() & 0170000) == 0120000; }
    }

    private static void commit(Plan plan) throws IOException {
        if (plan.candidate() == null) {
            unchanged(plan);
            if (plan.tighten()) restrictUnchanged(plan);
            return;
        }
        Path path = plan.path();
        Path temporary = plan.candidate();
        Snapshot created = Snapshot.read(temporary);
        if (created == null || !created.regular() || created.links() != 1 || (created.mode() & 07777) != PRIVATE) {
            throw new Failure("The staged server.conf is no longer a private regular file.");
        }
        if (plan.previous() != null) {
            if (plan.previous().uid() != created.uid()) {
                throw new Failure("server.conf is not owned by the service user. Match its owner to PUID before applying environment overrides.");
            }
            if (plan.previous().gid() != created.gid()) Files.setAttribute(temporary, "unix:gid", plan.previous().gid(), NOFOLLOW_LINKS);
        }
        try (var output = FileChannel.open(temporary, WRITE, NOFOLLOW_LINKS)) {
            output.force(true);
        }
        // The container initializer already holds the data-directory lock.
        unchanged(plan);
        try {
            Files.move(temporary, path, ATOMIC_MOVE, REPLACE_EXISTING);
        } catch (IOException e) {
            throw new Failure("Cannot atomically replace server.conf. If it is bind-mounted as a single file, mount the data directory instead or remove the environment overrides.");
        }
    }

    private static void restrictUnchanged(Plan plan) {
        if (plan.previous().links() == 1) {
            try {
                Files.setAttribute(plan.path(), "unix:mode", PRIVATE, NOFOLLOW_LINKS);
                return;
            } catch (IOException | UnsupportedOperationException | SecurityException ignored) {
                // Older configurations may be writable through group permissions
                // but not owned by the service user. Do not block an unchanged boot.
            }
        }
        System.err.println("configure: Cannot restrict permissions on unchanged server.conf. Check its owner, links and mode.");
    }

    private static void unchanged(Plan plan) throws IOException {
        if (!Objects.equals(plan.previous(), Snapshot.read(plan.path()))) {
            throw new Failure("server.conf changed during validation. Retry startup when no other process is editing it.");
        }
    }

    // Files created here remain private even if validation is killed. When
    // validation fails normally or times out, remove the unpublished candidate.
    private static final class Staging implements AutoCloseable {
        private Path candidate;
        private boolean closed;

        synchronized Path file(Path directory) throws IOException {
            if (closed) throw new IOException();
            if (candidate == null) candidate = Files.createTempFile(directory, ".server.conf-", ".conf", PRIVATE_MODE);
            return candidate;
        }

        @Override public synchronized void close() throws IOException {
            closed = true;
            if (candidate != null) Files.deleteIfExists(candidate);
        }
    }

    private static final class RejectIncludes implements ConfigIncluder, ConfigIncluderFile, ConfigIncluderURL, ConfigIncluderClasspath {
        @Override public ConfigIncluder withFallback(ConfigIncluder fallback) { return this; }
        @Override public ConfigObject include(ConfigIncludeContext context, String name) { return result(); }
        @Override public ConfigObject includeFile(ConfigIncludeContext context, File file) { return result(); }
        @Override public ConfigObject includeURL(ConfigIncludeContext context, URL url) { return result(); }
        @Override public ConfigObject includeResources(ConfigIncludeContext context, String name) { return result(); }
        private ConfigObject result() {
            throw new Failure("Includes are not allowed in environment values.");
        }
    }
}
