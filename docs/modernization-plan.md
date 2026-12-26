# Modernization plan

Preserve LinuxServer conventions and existing installations while updating the Suwayomi container. This roadmap describes work scope, not released features. Complete one checkpoint at a time; the owner approves moving to the next.

The approved base is LinuxServer.io Ubuntu Resolute, [pinned by index digest](build.md#update-the-base-image). It replaces Alpine-specific requirements in earlier planning material, including the owner's handoff. The LinuxServer conventions still apply.

| Checkpoint | Status | Scope and acceptance criteria |
| --- | --- | --- |
| 1. Build foundation | Complete | Pin the LinuxServer base and use a compatible Java runtime. Build for AMD64 and ARM64, validate automatic and pinned upstream artifacts, and prevent historical builds from rolling back `latest`. |
| 2. Storage and lifecycle | Complete | Preserve existing `/config` data without destructive migration. Verify permissions, effective-bind readiness, stop and restart behavior, and H2 integrity on disposable data. |
| 3. Environment and secrets | Complete | Verify upstream mappings, types, precedence, and legacy aliases. Apply HOCON changes atomically; preserve saved settings on failure and test unset values, `false`, zero, structured values, and secrets. |
| 4. Integrations and deployment | Complete | Test H2 and PostgreSQL persistence and recovery, and FlareSolverr-compatible solvers including Byparr. Supply validated Compose examples. Do not migrate H2 to PostgreSQL automatically. |
| 5. JVM and WebView | Complete; native ARM64 run pending | Use Suwayomi's native KCEF download on LinuxServer.io Ubuntu Resolute with supervised Xvfb. Preserve JVM defaults and external solvers. Verify disabled KCEF, first download, reuse, upgrades, rendering, shutdown, restart and `FILE__` compatibility. Measure image size and idle overhead, preserve Docker isolation and document upstream limits. |
| 6. CI and upstream drift | Ready to commit; hosted runs pending | Detect upstream mapping and runtime drift without executing upstream scripts. Share regression checks between PR and release workflows. Require native AMD64 and ARM64 lifecycle and WebView passes before publishing the tested images. |
| 7. Documentation and release review | Planned | Verify the published usage, configuration reference, examples, upgrade guidance, and maintenance procedures against the final implementation. |
