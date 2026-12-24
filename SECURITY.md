# Security

## Reporting a vulnerability

Use [GitHub private vulnerability reporting](https://github.com/JuanFontes/curlimp/security/advisories/new) for suspected security vulnerabilities. Include the Curlimp version, platform, minimal reproduction, relevant options, and expected impact. Remove credentials and private response content. Do not publish exploit details in a public issue before coordination.

Security fixes target the latest stable release. Older versions do not receive a separate maintenance guarantee. A report or automated alert is a starting point for investigation; no response-time guarantee is made.

## Dependency monitoring

- Dependabot alerts and security updates cover dependencies recognized by GitHub. Weekly version updates cover website npm packages, GitHub Actions, Python lint tools, and the Debian, Rust and Wolfi images in `docker/Dockerfile.build`. Major npm/action updates remain separate from grouped minor/patch updates. Updates require review and the applicable CI checks; automatic merge is not configured.
- The root Dockerfile's published Curlimp version stays under release control. Native dependencies pinned in CMake and `engine.lock` require explicit source, hash, patch, and compatibility review. Cargo currently has no external crates; add Cargo monitoring when that changes.
- The **Dependency review** PR check rejects newly introduced known high/critical vulnerabilities in supported dependency changes, including development dependencies. Lower-severity findings remain visible for triage. It does not assess arbitrary native pins or establish the safety of the whole repository.
- Actions remain pinned to commit SHAs. Dependabot can update these pins, but GitHub documents that its Actions vulnerability alerts require semantic version references; SHA pins are not fully covered by those alerts.
- Repository secret scanning and push protection detect supported credential patterns. They do not detect every secret; generated test fixtures are not production credentials.

## Source analysis

[CodeQL](.github/workflows/codeql.yml) analyzes Rust and C on relevant pull requests and pushes to `main`, weekly and on manual runs. Rust uses the [no-build mode](https://docs.github.com/en/code-security/reference/code-scanning/codeql/build-options-for-compiled-languages) with the patched curl headers available to the build script. The C job traces compilation of `native/bridge.c`, `tests/ngtcp2_qlog.c` and `vendor/engine/tests/nghttp2_stop_reading.c`. Neither job builds the full native engine. Review the workflow and the repository's code scanning alerts separately from dependency alerts.

## Published artifact scans

[Scan published artifacts](.github/workflows/artifact-scan.yml) checks a stable release on publication. Scheduled weekly and manual runs check the latest stable release. The workflow has read-only access. It never executes the downloaded CLI or starts the published containers.

1. Resolve the release and its tag. Verify the six SHA-256 entries and the Sigstore signature against the main release workflow and source revision.
2. Resolve the Docker tag and require the index digest recorded in the release notes. Compare files and symlink targets from both Linux images with the corresponding signed runtime archives. This comparison excludes image configuration and permissions. The release signature does not cover Docker images.
3. Scan copies of all three CycloneDX inventories with Grype. Use the runtime stage from the tagged source revision to select the distribution. Linux releases from 0.5.6 include Wolfi APK package names, versions and origins. Older signed releases use Debian 12 source mappings. The scanner compares the inventories with the files inside the verified archives and leaves the signed downloads unchanged.
4. Cross-check the [open GCC and BoringSSL advisories](#open-gcc-and-boringssl-advisories) against each relevant inventory, even when Grype reports no matches.

The [Wolfi APK advisory feed](https://oss.anchore.com/docs/capabilities/apk/) can omit vulnerabilities without published fixes. Check upstream advisories separately, especially for glibc and GCC. A package match may concern code outside the shipped runtime. A clean report cannot establish that the runtime is free of vulnerabilities.

Read the job summary and the `artifact-scan` evidence even on successful runs. Unreviewed High or Critical matches with an available fix or unknown fix status fail the scan. Those with no listed fix produce warnings and still need triage. The report retains lower severity matches and reviewed findings. A verification, coverage or scanner failure means the scan is incomplete. This post-publication workflow does not block or roll back a release.

### Open GCC and BoringSSL advisories

The artifact scan refreshes three [CVE records](https://github.com/CVEProject/cvelistV5) and checks the [Wolfi package fix feed](https://packages.wolfi.dev/os/security.json) for Wolfi releases. The review baseline comes from Curlimp 0.5.6.

- Both Linux bundles ship `libstdc++` and `libgcc` from Wolfi GCC `16.2.0-r5`. Check the [Wolfi recipe](https://github.com/wolfi-dev/os/blob/main/gcc.yaml) for the [GCC 16 aligned allocation fix](https://github.com/gcc-mirror/gcc/commit/d6f4bc858383e071b1a1e2b303f6622b614c37a1) for [CVE-2026-95619](https://www.cve.org/CVERecord?id=CVE-2026-95619). The [GCC 16 fix](https://github.com/gcc-mirror/gcc/commit/4fcaf5b1154d9cb929c5e47b509f59a801e94a5c) for [CVE-2026-102010](https://www.cve.org/CVERecord?id=CVE-2026-102010) concerns a template header. Check the build headers separately because Curlimp compiles on Debian. RPM fixed versions do not establish Wolfi coverage.
- Both Linux bundles and macOS arm64 use a [BoringSSL revision from July 2026](https://github.com/google/boringssl/commit/156c7b75ae9b8c3b3f847acf264f17594c3859fb). [CVE-2018-12440](https://www.cve.org/CVERecord?id=CVE-2018-12440) describes versions through June 14, 2018. A generic CPE match against a Git hash cannot determine applicability.

The job warns about these open checks and saves the CVE records, relevant Wolfi fixes, signed component inputs and per-platform matches in `advisory-watch.json`. It fails for fresh review if Wolfi lists a fix, the tracked APK versions or BoringSSL revision, archive or patch hashes change, or a CVE issuer changes descriptions, affected products or metrics. Missing sources make the scan incomplete. Review the evidence before updating the baseline in `scripts/artifact_scan.py`. These checks never suppress a Grype finding.

## Native advisory coverage

The **Native dependency maintenance report** runs weekly, manually, and after relevant changes on `main`. It queries curl's official advisory feed and published GitHub advisories for Brotli, BoringSSL, nghttp2, ngtcp2, nghttp3, zlib, zstd, c-ares, and libpsl. An empty upstream feed does not prove the absence of vulnerabilities. libidn2, Git-only applicability, and interactions with our patches still require manual review.

For Brotli, Zstandard and zlib, the report also collects CVE identifiers from stable GitHub releases at or above the pinned version and from matching product names in the [CISA KEV catalog](https://github.com/cisagov/kev-data). It checks the published [CVE records](https://github.com/CVEProject/cvelistV5) against the pinned versions. An unsupported range or missing source makes the report incomplete. Neither source lists every issue. A CVE can be absent from both sources or use an unrecognized product name.

The report writes Markdown and JSON evidence even when attention is required:

| Exit code | Meaning                                                                                                 |
| --------- | ------------------------------------------------------------------------------------------------------- |
| `0`       | Integrated sources completed without unresolved matching advisories; manual coverage limits still apply |
| `1`       | A source, schema, or applicability check failed; the report is incomplete                               |
| `2`       | Sources completed, but one or more advisories require triage                                            |

Reviewed backports are accepted only for their specific advisory IDs and expected patch digests. The ngtcp2 and c-ares dispositions also require the exact pinned archive, version, build recipe, and affected/patched metadata; changes reopen triage. New advisories are not automatically dismissed because a dependency is patched. Ambiguous ranges and conflicting affected/patched metadata require review. The live report is an alerting workflow, separate from the required PR check; its failures must be investigated, not hidden with `continue-on-error` or broad ignore rules.

To inspect a report locally:

```sh
python3 scripts/dependency_report.py --output dependency-report
```

An optional `GITHUB_TOKEN` increases the GitHub API rate limit. Tokens are sent only to the GitHub API. Reports do not update dependencies, create issues, or publish releases. See [CONTRIBUTING.md](CONTRIBUTING.md#engine-inputs-and-updates) for the native update procedure.

## Reviewed native advisories

These dispositions remain visible in the JSON and Markdown report, with the original affected/patched metadata and review sources. They apply only to the exact inputs checked by `scripts/dependency_report.py`; they do not ignore new advisories or infer safety from a generic minimum version.

### Brotli and Zstandard response decoding

Curlimp 0.5.4 updates [Brotli to 1.2.1](https://github.com/google/brotli/releases/tag/v1.2.1) for CVE-2026-111497 and [Zstandard to 1.6.0](https://github.com/meta/zstd/releases/tag/v1.6.0) for CVE-2026-124851. Both decoders handle compressed HTTP responses when browser profiles enable automatic decompression. The dependency report returned empty GitHub advisory feeds for these projects on 2026-12-24. Check upstream release notes and published CVE records even when the report has no pending advisories.

Curlimp 0.5.5 and 0.5.6 use [zlib 1.4](https://github.com/madler/zlib/releases/tag/v1.4). The report accepts the numeric custom range in [CVE-2026-85091](https://www.cve.org/CVERecord?id=CVE-2026-85091) for that record only. The release notes also reference [CVE-2026-4738](https://www.cve.org/CVERecord?id=CVE-2026-4738). Its record covers GDAL's bundled `contrib/infback9` module, which Curlimp does not build. The report keeps this distinction visible and requires review if the affected product or module changes.

### nghttp2 artifact matches

The 0.5.5 and 0.5.6 inventories list nghttp2 1.63.0. The build includes the [upstream fix](https://github.com/nghttp2/nghttp2/commit/5c7df8fa815ac1004d9ecb9d1f7595c4d37f46e1) for [CVE-2026-27135](https://github.com/nghttp2/nghttp2/security/advisories/GHSA-6933-cjhr-5qg6) in `vendor/engine/patches/nghttp2.patch`. [CVE-2026-58055](https://www.cve.org/CVERecord?id=CVE-2026-58055) covers the nghttpx proxy. The build selects `ENABLE_LIB_ONLY=ON` and omits that proxy.

The artifact report keeps these two matches and the ngtcp2 qlog backport below visible. The dispositions require the reviewed advisory identifiers and descriptions, component version, source archive hash, patch hash and vendor manifest hash. Changes require fresh review.

### ngtcp2: CVE-2026-40170 / GHSA-f523-465f-8c8f

Curlimp 0.5.1 adds the [official qlog fix](https://github.com/ngtcp2/ngtcp2/commit/708a7640c1f48fb8ffb540c4b8ea5b4c1dfb8ee5) to `vendor/engine/patches/ngtcp2.patch`, while retaining ngtcp2 1.20.0 and the existing browser-related changes. The [advisory](https://github.com/ngtcp2/ngtcp2/security/advisories/GHSA-f523-465f-8c8f) covers a stack buffer overflow when qlog serializes peer transport parameters; upstream fixes it in 1.22.1. The backport enlarges the parameter-event buffer as upstream prescribes.

`python3 tests/native_security.py` downloads and verifies the pinned archive, applies the complete vendored ngtcp2 patch, and compiles its core with AddressSanitizer in a temporary directory. It checks complete serialized events with long transport parameters, optional fields, both endpoint roles, and disabled logging. The regression reproduced the overflow before the fix and passes with it. CI runs it on Linux amd64/arm64 and macOS arm64. Sanitizer instrumentation is confined to the test build and is not shipped in runtime images or native downloads.

### c-ares: CVE-2026-33630 / GHSA-6wfj-rwm7-3542

The [advisory](https://github.com/c-ares/c-ares/security/advisories/GHSA-6wfj-rwm7-3542) lists an unbounded affected range, `> 1.32.3`, but identifies 1.34.7 as patched. Its description and the [official changelog](https://c-ares.org/changelog.html) say the query-completion fix shipped in 1.34.7. Version 1.34.9 retains that fix and adds further DNS and callback safety fixes.

The reviewed disposition is **fixed-in-pinned-source**, restricted to c-ares 1.34.9 and archive SHA-256 `9364b70a12eb59a06830fb488d9357f90100dff0d98b23ea3593a183d43e6f2f`. Evidence checked on 2026-12-24 follows.

- The [v1.34 fix commit](https://github.com/c-ares/c-ares/commit/d823199b688052dcdc1646f2ab4cb8c16b1c644a) consolidates deferred query completion and fixes reentrant double-free handling.
- [The 1.34.9 tag descends from that commit](https://github.com/c-ares/c-ares/compare/d823199b688052dcdc1646f2ab4cb8c16b1c644a...v1.34.9); the later changes do not revert the affected implementation.
- In the verified archive, `src/lib/ares_process.c` retains the iterative `ares_flush_requeue` loop and detaches queries before dispatching completion callbacks. The file SHA-256 is `6595fe586b819c7aecbca3d7ddb0fb17b57024b7e2b89166c92a31fed61773cf`.
- `test/ares-test-mock.cc` retains the deep retry and reentrant cancellation regressions. Its SHA-256 is `e5ffe1d425ed32bffa83a71254702b64e6a95f922dc6ed19dc2bcfa7ffe3e527`.
- The reviewed build recipe applies no local c-ares patch. The reporter checks its digest, the source version/hash, and the exact conflicting metadata before applying this disposition.

This is a review of one advisory against one source archive, not a claim that every c-ares version after 1.34.7 is unaffected by every vulnerability. Older pins, modified sources or recipes, different IDs, and changed affected/patched metadata remain actionable.

## Validation limits

Dependency monitoring does not establish browser fingerprint equivalence or detect every vulnerability in Rust, C, native libraries, or packaged system components. The release SBOMs inventory recorded native inputs and bundled runtime packages. They exclude build tools, host libraries and unrecorded transitive dependencies. Keep credentials out of commands and logs shared publicly; exported responses may contain sensitive data.
