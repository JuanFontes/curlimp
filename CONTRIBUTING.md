# Contributing

For the published image and request examples, start with the [README](README.md#quick-start). Run the commands below from the repository root.

## Documentation website

The static GitHub Pages site lives in `website/`. See [website/README.md](website/README.md) for local development, content structure, SEO and deployment. Run `npm ci`, `npm run build` and `npm run check` from that directory for site changes. Keep public request examples on httpbin status endpoints and preserve accurate notes about empty bodies and intentional errors. Site-only edits do not require rebuilding native engines.

## Propose a change

For a substantial feature, dependency update, or browser-profile change, describe the problem, intended behavior, and validation approach before implementing it. Bug reports should include the image tag or digest, CPU architecture, CLI version, a minimal command, and expected versus actual behavior. Remove credentials, cookies, and private request data from reports and logs.

Keep code, comments, documentation, and commit messages in English. Keep each pull request focused, preserve response bytes and the documented CLI behavior, and report unsupported options explicitly. Preserve third-party license notices and the engine's verified input manifest.

## Build and test locally

Use Docker with Linux container support and BuildKit. Docker supplies the compilers and native dependencies. The initial source build needs network access; this path packages Linux amd64 and arm64 runtimes. For native macOS, use the [Apple Silicon build](#build-on-macos-apple-silicon) below.

The root `Dockerfile` derives an image from a **ready-to-run runtime**, selected with `RUNTIME_IMAGE`. It does not compile code or download source archives. `docker/Dockerfile.build` owns compilation, tests, complete runtime export, and the optional Wolfi diagnostic image.

Build source changes with the maintainer Dockerfile. These commands target Linux arm64; use `linux/amd64` in both commands for amd64:

```sh
docker build -f docker/Dockerfile.build --platform linux/arm64 \
  --target runtime -t curlimp:runtime .

docker build --platform linux/arm64 \
  --build-arg RUNTIME_IMAGE=curlimp:runtime \
  -t curlimp:local .
docker run --rm curlimp:local --version
```

The runtime is already executable. The second build derives the distribution image; its explicit override makes it use local changes instead of the published release. Use the same Docker daemon builder for both local builds. The initial source build downloads dependencies and compiler images; subsequent builds reuse cached native compilation when available.

```sh
# Compile and run parser, HTTP/TLS/HTTP2, and minimal filesystem tests.
docker build -f docker/Dockerfile.build --platform linux/arm64 \
  --target test-minimal -t curlimp:test-local .

# Optional Wolfi runtime with a shell for diagnostics.
docker build -f docker/Dockerfile.build --platform linux/arm64 \
  --target runtime-wolfi -t curlimp:debug .
```

`NATIVE_JOBS` defaults to 4; smaller builders can use `--build-arg NATIVE_JOBS=2`. CLI-only changes reuse native compilation layers when cached. Dockerfile-specific ignore rules include only source-build inputs and exclude generated or local files; distribution builds need no local files. Update `docker/Dockerfile.build.dockerignore` when adding a new build input outside the listed paths. The GitHub Actions workflow tests each architecture with an isolated Buildx builder and a persistent cache, exports runtime files into the runner filesystem, and loads the tested runtime into the Docker daemon before deriving the distribution image. It also packages Linux downloads, runs the extracted launcher directly on each native runner, and uploads the tested archives as workflow artifacts. It also retains the tested Docker images for seven days. It does not publish automatically; the separate release workflow consumes a successful run.

### CI cache and validation

The required PR workflow starts with **Lint and formatting** in `pull-request.yml`. This job checks the entire maintained source set without compiling the native engine. Only a successful gate starts dependency review and the applicable runtime/site jobs. Failed or cancelled lint prevents those downstream jobs from starting. The final **PR checks** result requires all selected jobs in this workflow to succeed. Unexpected skips fail that check.

The quality job also runs on `main` to validate merged source and populate npm/pip download caches that later PRs can restore. Those runs do not invoke the downstream PR workflows again. Packages are still installed from their pinned manifests; downloaded archives are cached, not check results.

| Files                                                    | Fast check                                                              |
| -------------------------------------------------------- | ----------------------------------------------------------------------- |
| Rust                                                     | `cargo fmt --all -- --check` with Rust 1.90.0                           |
| Markdown, YAML, JSON, Astro, JavaScript, TypeScript, CSS | Prettier with the website's locked version and Astro plugin             |
| Python scripts and tests                                 | Ruff syntax and Pyflakes checks (`E9`, `F`)                             |
| POSIX shell scripts                                      | ShellCheck, including sourced files                                     |
| GitHub Actions                                           | actionlint, including workflow dependencies and embedded shell commands |

Imported files under `vendor/` and third-party notices are excluded from automatic formatting. Python keeps its existing whitespace conventions. The C bridge still compiles with `-Wall -Wextra -Werror` in runtime builds; this fast gate does not replace compiler diagnostics, integration tests, or browser fingerprint validation. Zsh completion remains covered by the native completion tests.

To run the same gate locally, install Rust 1.90.0 with its `rustfmt` component, Node.js 24, Python 3.11+, and [actionlint 1.7.12](https://github.com/rhysd/actionlint/releases/tag/v1.7.12). Then run:

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r .github/requirements.txt
npm ci --ignore-scripts --prefix website
RUSTUP_TOOLCHAIN=1.90.0 python3 scripts/check-quality.py

# Apply Rust and Prettier formatting, then run the remaining checks.
RUSTUP_TOOLCHAIN=1.90.0 python3 scripts/check-quality.py --format
python3 tests/pr_checks.py
```

PR routing depends on the changed files. Website dependencies and site-only changes validate the website without native builds. Platform-specific changes select the affected platform. Changes to shared native sources, CLI code, runtime workflows and unknown paths validate Linux amd64/arm64 and macOS. Routing includes removals and both sides of a rename, and a missing comparison revision fails the gate.

Runtime CI also runs on relevant pushes to `main` and manual dispatch. PRs test the selected bundles, images and site locally on the runners. They skip image archiving and artifact uploads. Full main-branch and manual runtime builds upload the tested bundles and images for release promotion. Branch pushes do not start a second build alongside their pull request. New PR validation runs cancel obsolete runs for the same pull request. Release publication remains serialized. The site uses one reusable build workflow for PR validation and production packaging. Deployment permissions remain in the separate main-branch Pages workflow.

Linux uses GitHub Actions BuildKit caches separated by architecture. Input changes invalidate their dependent layers. Intermediate native build trees are removed before the installed engine layer is saved. The `test-tools` stage compiles the Rust test executables with `--no-run`. The `test` and `test-minimal` stages bypass cache so parser, completion, HTTP/TLS/HTTP2, export and minimal-runtime tests execute on every build. The upstream `make checkbuild` feature assertions run against the installed native executable even on cache hits, on both Linux and macOS. Extracted download tests also always run.

macOS caches the installed native engine and Cargo workspace separately. The native key includes vendored inputs, build scripts, OS/architecture, deployment target, compiler, SDK and native build-tool versions. `build-macos.sh WORKSPACE JOBS --engine-only` supplies this CI path. The normal command still builds both the engine and CLI.

The Cargo key includes the verified native manifest, build location, Rust and Cargo versions, compiler settings and compiled inputs. The cached workspace keeps a copy of those inputs alongside the target directory so a fresh checkout does not reset their timestamps. CI verifies the staged sources against the checkout before reuse. Both caches verify file inventories, hashes, permissions and symlink targets. Invalid or incomplete entries trigger a fresh build. Cargo still checks freshness and runs the tests. New caches are saved only after the extracted bundle passes its tests.

There are no fallback macOS restore keys. GitHub isolates pull-request caches from the default branch. A cache miss is a normal source build. To refresh cached system packages/certificates or recover from a bad cache, delete the affected Actions caches or bump the cache generations in `ci.yml` (`runtime-ARCH-v1`, `macos-native-v1` and `macos-cargo-v1`). Cache reuse does not establish byte-for-byte reproducibility.

The cache and publication helpers have focused, network-free tests:

```sh
python3 tests/native_cache.py
python3 tests/cargo_cache.py
python3 tests/source_download.py
python3 tests/published_release.py
```

### Derive your own image from a ready-made runtime

The root `Dockerfile` defaults to the published runtime. Build a local runtime with the maintainer Dockerfile and override `RUNTIME_IMAGE` to test your changes:

```sh
docker build --build-arg RUNTIME_IMAGE=curlimp:local -t curlimp:distribution-local .
docker run --rm curlimp:distribution-local --version
```

Override `RUNTIME_IMAGE` to select another runtime image. An inaccessible image fails the build without falling back to source compilation. Docker may resolve or download the selected image and Dockerfile frontend.

### Profile parsing and completion

`src/profiles.txt` is the catalog consumed by the parser, completion engine, validated profile listing and website. `src/completion.rs` uses literal prefix matching and the parser's option arities. `completions/_curlimp` only connects Zsh to that Rust logic. No shell script carries a separate profile list. The hidden `--complete-profiles` action is an internal shell integration interface, not a request mode.

After building the CLI, run `cargo test --locked --lib --test cli`, then `CLI=/absolute/path/to/curlimp python3 tests/completion.py` and `CLI=/absolute/path/to/curlimp python3 tests/zsh_completion.py`. The latter opens a clean Zsh PTY to verify actual Tab insertion, menu selection and Enter behavior. These checks need Python 3.11+ and Zsh. Completion does not configure the user's shell or run HTTP requests.

### Export artifacts

```sh
# Shared engine library, matching headers, licenses, and source provenance.
docker build -f docker/Dockerfile.build --platform linux/arm64 \
  --target engine-artifacts --output type=local,dest=dist/engine-arm64 .

# Complete runtime filesystem, exported under rootfs/.
docker build -f docker/Dockerfile.build --platform linux/arm64 \
  --target runtime-artifacts --output type=local,dest=dist/runtime/arm64 .
```

Use `linux/amd64` and distinct output directories for amd64. Use an empty export directory when replacing artifacts: the exporter does not remove obsolete files. The root Dockerfile consumes a runtime image, not these directories. A local image must be available to the selected Docker daemon builder; an isolated buildx container builder requires a registry image instead.

Engine exports target Linux glibc on Debian bookworm and are not universal Linux binaries. They contain shared libraries, not a merged static library. The Linux CLI bundles below include the glibc loader and runtime libraries. They are not single static executables. macOS uses the separate native build and package path below; Windows packages are not available.

### Package a Linux download

After exporting a complete runtime, use Python 3.11 or newer to create a bundle. Match `--arch` to the exported architecture. The archive version defaults to `package.version` in `Cargo.toml`, the same source used by the CLI and CI:

```sh
python3 scripts/package-release.py \
  --rootfs dist/runtime/arm64/rootfs --arch arm64 \
  --revision "$(git rev-parse HEAD)" --output dist/release
python3 tests/release_package.py
```

An explicit `--version` override remains available for packaging experiments; official releases use the manifest version. CI checks that the extracted CLI reports that same version.

The packager checks key ELF architectures, required runtime files and license notices, converts rootfs-absolute links to relative links, and rejects dangling or escaping links. It refuses to overwrite an archive. Archive timestamps and ownership are normalized; this does not make the underlying source build reproducible. `release.json` records the supplied source revision, so build from a clean checkout of that revision.

The launcher invokes the bundled dynamic loader with an explicit library path and preserves arguments, streams, working directory and exit status. It supplies the bundled CA file through `SSL_CERT_FILE` only when neither `CURL_CA_BUNDLE` nor `SSL_CERT_FILE` is nonempty, so a directory-only `SSL_CERT_DIR` setting combines with the bundled CA file. Explicit `CURL_CA_BUNDLE` and CLI `--cacert` retain their precedence and suppress the environment directory. The launcher sets `LOCPATH` to the packaged glibc locale directory. The Linux CLI selects UTF-8 for character conversion so libidn2 can process internationalized hostnames even under `LC_ALL=C`. Run `CLI=/path/to/extracted/curlimp python3 tests/idn.py` to check the extracted launcher against a loopback proxy. System DNS/NSS configuration remains host-controlled. Ubuntu 24.04 is the native CI validation target; do not infer support for all Linux distributions.

### Build on macOS Apple Silicon

Use a native ARM64 shell on an Apple Silicon Mac with Apple's Command Line Tools, Rust 1.85 or newer, CMake, Ninja, Go, Perl, patch, and make. The CI runner uses macOS 15 and Rust 1.90.0. Source downloads need network access. Python 3.12 or newer is used for packaging tests; OpenSSL and `nghttpd` from nghttp2 provide the TLS/HTTP2 fixtures.

With Homebrew installed, build/test tools can be installed with `brew install cmake ninja go nghttp2 openssl@3 python`. Install Rust separately if needed. Python 3 generates the native engine's built-in Public Suffix List and runs integration checks. These are developer dependencies; the resulting download does not need Homebrew to run.

```sh
# Use a fresh absolute workspace outside the checkout.
workspace="$TMPDIR/curlimp-macos-build"
sh scripts/build-macos.sh "$workspace" 4

# Test the CLI and the packager's real Mach-O fixtures.
CURL_IMPERSONATE_DIR="$workspace/native" CARGO_TARGET_DIR="$workspace/target" \
  cargo test --release --locked --lib --test cli
python3 tests/macos_package.py

# Package a clean, committed checkout using its actual source revision.
python3 scripts/package-macos.py \
  --binary "$workspace/target/release/curlimp" \
  --native-prefix "$workspace/native" \
  --revision "$(git rev-parse HEAD)" --output dist/release

# Run the extracted download, including mandatory HTTP2 tests.
bundle="curlimp-$(python3 scripts/release_version.py)-macos-arm64"
tar -xzf "dist/release/$bundle.tar.gz" -C dist/release
export CLI="$PWD/dist/release/$bundle/curlimp"
export PATH="$(brew --prefix openssl@3)/bin:$(brew --prefix nghttp2)/bin:$PATH"
REQUIRE_HTTP2=1 python3 tests/compat.py
python3 tests/protocols.py
python3 tests/release_tls.py
python3 tests/exports.py
python3 tests/transfers.py
"$CLI" -sS --fail \
  --connect-timeout 10 --max-time 30 -o /dev/null https://httpbin.org/status/200
```

The helper verifies vendored inputs, builds and checks the native engine, collects dependency licenses and provenance, and compiles the Rust CLI. AppleIDN is used instead of libidn2. `MACOSX_DEPLOYMENT_TARGET` defaults to `13.0`; that compile setting is not a claim that older macOS versions have been tested. Use a workspace without commas and a fresh native installation prefix.

The packager requires thin ARM64 Mach-O inputs and rejects non-system dependencies other than the bundled engine. It copies the CLI and engine, removes build-directory RPATHs, uses `@executable_path/lib`, and signs both copies ad hoc. Originals remain unchanged. Required dependency notices and provenance are included, and existing archives are not overwritten. The package is not Developer ID signed or notarized. CI tests the extracted archive in a path with spaces; it does not test Gatekeeper's downloaded-file approval flow.

### Publish a release

Only the manual **Publish tested release** workflow on `main` can sign a release candidate. Its default mode prepares signed downloads for the maintainer. Signing uses a short-lived GitHub Actions identity and records the signature in Sigstore's public transparency log. The signing job can read CI artifacts and request an OIDC token. It has no repository write permission or Docker credentials. PRs never sign.

1. Update `Cargo.toml`, `Cargo.lock`, the root Dockerfile's versioned default, the changelog, versioned examples, Docker Hub documentation and `.github/release-notes/VERSION.md`. Keep `docker/description.txt` within 100 characters. Run `python3 scripts/check-distribution.py` and merge the release source into `main`.
2. Wait for **Build and package runtime** to pass on that exact revision. Use its run ID before the tested Docker images expire after seven days. Existing tags, releases or Docker versions, a moved branch, an untrusted CI run or mismatched archives stop preparation.
3. Run **Publish tested release** on `main` with that CI run ID. Leave `publish` off for local promotion. The workflow preserves the three tested archives, generates three CycloneDX 1.6 inventories, signs `SHA256SUMS` using Cosign and verifies the signature. The `signed-release` artifact contains all eight files for seven days.
4. Download and verify the candidate from the signing run in a clean checkout of the same commit. Use Cosign 3.1.7 or a compatible version. Check the run, repository, revision and personal login before publishing. Keep all eight files together. Use the original runtime run for Docker images.

```sh
gh run download "$SIGNING_RUN_ID" -R JuanFontes/curlimp -n signed-release --dir dist/release
python3 scripts/release_signing.py verify --release-dir dist/release --revision "$(git rev-parse HEAD)"
gh api user --jq .login
```

For unattended promotion, explicitly enable `publish` on the original dispatch. This separate job needs `DOCKERHUB_USERNAME`, `DOCKERHUB_TOKEN` (push and repository metadata) and `RELEASE_GITHUB_TOKEN` (personal repository contents write access for `JuanFontes`). It checks the account before changing tags. The default preparation path needs none of these secrets. Do not place credentials in files or logs.

For either promotion path, verify each tested Docker image's architecture, revision, version and entrypoint. Push the `build-COMMIT-ARCH` staging tags and create the versioned multiarch image. Include the immutable image digest, commit and CI run in the draft release notes. Download the draft again, compare every file to the candidate and reverify the signed manifest. Immediately before publication, use `scripts/release_policy.py` to query the current stable release. Publish the versioned release with `--latest=false`. Only a newer stable SemVer core promotes Docker `latest`, updates the stable Docker Hub text and becomes GitHub Latest. An explicit HTTP 404 allows the first stable release. Other API errors stop promotion. Verify anonymous downloads and pulls, both image platforms, the Docker Hub page, Homebrew and the public site. Pin the root Dockerfile to the published multiarch digest in a follow-up.

The release workflow intentionally stops if the version already exists. If publication is interrupted, inspect the registry, draft release and logs before recovering; do not delete or overwrite published versioned assets just to rerun it. Use a new version for changed binaries. Stable-channel promotion is sequential across services, not transactional: a failed Docker promotion or Hub update stops subsequent steps, including GitHub Latest. The versioned release remains available; inspect partial channel updates before manual recovery and rerun the shared policy against the current stable release. Refresh only Docker Hub text with `python3 scripts/update-dockerhub.py` and the same two environment variables.

After a successful release workflow, the Pages workflow rebuilds and checks the site. Production deployment requires the current latest stable GitHub release to match `Cargo.toml`, all three native archives, their CycloneDX inventories, `SHA256SUMS` and its Sigstore bundle for 0.5.4 and later, and an active Docker version tag for Linux amd64/arm64. Until those downloads exist, the previous public site stays online. The gate runs before building a production deployment and again immediately before deploying it. API failures fail the publication check instead of bypassing it. See [website/README.md](website/README.md#publish).

### Homebrew distribution

The separate personal repository [JuanFontes/homebrew-tap](https://github.com/JuanFontes/homebrew-tap) packages the published native archives; no additional engine build is needed. Its hourly **Update Curlimp** workflow reads this repository's latest stable release, verifies all three archives against GitHub asset digests and `SHA256SUMS`, and tests installation, usage, completion, and uninstall on the supported native architectures before committing the exact tested formula. It needs no write credential for this repository.

After a release, check the tap's update workflow. Schedules can be delayed or disabled by GitHub after inactivity; a maintainer can trigger it manually, including a **verify_current** check without changing versions. Missing assets, checksum failures, failed package tests, and concurrent changes to the tap stop publication. Keep release archives immutable and publish a new version for changed binaries. See the [tap maintenance guide](https://github.com/JuanFontes/homebrew-tap#release-maintenance).

### Engine inputs and updates

`engine.lock` pins the checksum manifest of the local engine snapshot and the separate libidn2 source archive. The vendored CMake superbuild pins the remaining dependency sources. `scripts/prepare-engine.sh` checks the manifest and imported files before use; `scripts/build-engine.sh` (Linux) and `scripts/build-macos.sh` (Apple Silicon) compile them and run native feature checks. The native API bridge uses matching headers and libraries. Native profile definitions are compiled into the engine; `src/profiles.txt` lists their names and is embedded in the CLI at compile time.

Run `python3 tests/dependency_report.py` for offline reporting-policy checks. To inspect current releases and upstream security advisories, run `python3 scripts/dependency_report.py --output dependency-report`. The Monday/manual dependency-report workflow also runs after relevant changes on `main`. It saves Markdown and JSON evidence without changing repository state or posting issues. Exit code `1` means a source or applicability check failed; `2` means advisories still need triage. Neither is a clean security result. The reporter covers curl's explicit affected-version lists and published GitHub advisories in the native projects' repositories. For Brotli, Zstandard and zlib it also checks CVEs from upstream release notes and the CISA KEV catalog against published CVE records. Empty feeds, libidn2, Git-only applicability, and patch interactions still require manual review. See [SECURITY.md](SECURITY.md#native-advisory-coverage) for exact coverage and interpretation.

nghttp2 remains pinned to 1.63.0 for legacy HTTP/2 priorities, with the official CVE-2026-27135 fix backported. ngtcp2 1.20.0 also carries the official CVE-2026-40170 backport, checked with `python3 tests/native_security.py` on all supported native CI platforms. That focused test needs CMake, a C compiler with AddressSanitizer, patch, curl, and Python 3.12 or newer; it builds temporary test artifacts separately from the runtime. The reporter recognizes reviewed patch digests and the exact c-ares 1.34.9 source disposition documented in [SECURITY.md](SECURITY.md#reviewed-native-advisories), not arbitrary local fixes. Newer native releases are review candidates, not automatic upgrades. Source updates require verified hashes, reviewed patches, a regenerated vendor manifest and `engine.lock`, fresh native build/checkbuild, and affected protocol or compression tests. Follow the project's patch-approval rule before changing a patch.

### Automated dependency updates

Run `python3 tests/artifact_scan.py` and `python3 tests/release_signing.py` when modifying the [published artifact checks](SECURITY.md#published-artifact-scans). These tests run offline. For a live check, run **Scan published artifacts** on `main` and inspect the job summary and the `artifact-scan` artifact. Review the runtime digest, package origins, license texts under `licenses/wolfi/` and native component list when changing runtime inputs. Keep the Debian 12 scanner mapping for older signed releases.

Dependabot proposes weekly updates for website npm packages, SHA-pinned GitHub Actions, Python lint tools, and images in `docker/Dockerfile.build`. Compatible npm/action updates are grouped; major updates stay separate. Security update PRs are independent of that weekly schedule. No automatic merge is configured. The root Dockerfile stays aligned with release promotion, and native CMake pins are not edited by Dependabot. Add a Cargo entry if external Rust crates are introduced.

The **Dependency review** check runs on every PR and rejects introduced known high/critical dependency vulnerabilities, including build/development dependencies. **Native reporting policy** runs the offline reporter tests. Reporting-only changes do not trigger native runtime builds; changes to build workflows, native inputs, and builder images run the platform checks described below. Dependabot PRs use read-only credentials and do not receive publication secrets. Review changes to Actions and Docker images carefully: automatic proposals are not a trust decision. Security alerts, secret scanning, push protection, private reporting, and required checks are repository settings, separate from the committed workflow files.

The PR workflow runs **Lint and formatting** before dependency review and the selected runtime and site checks. [CodeQL](.github/workflows/codeql.yml) runs independently on changes to its workflow, Rust and C sources, or engine inputs. Changes confined to the security scanning tools do not trigger native runtime builds. The same path rules apply to contributors and Dependabot.

| Change                                                                                                            | Additional PR validation                                      |
| ----------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------- |
| Only SHA/version-comment updates to existing `checkout`, `setup-node`, or `setup-python` steps in the quality job | None: the required lint gate already runs the updated Actions |
| Pages Actions, website dependencies, or public examples                                                           | Website build and checks                                      |
| Only adding or changing the SHA-256 digest for the same runtime version in the root `Dockerfile`                  | Published image checks on Linux amd64 and arm64               |
| Only Linux builder, container or package inputs such as `docker/Dockerfile.build`                                 | Linux amd64 and arm64 builds and tests                        |
| Only Apple Silicon tooling, cache or package inputs such as `scripts/package-macos.py`                            | macOS build and tests                                         |
| Runtime build/cache Actions, shared native inputs, mixed platforms or unknown paths                               | Linux amd64/arm64 and macOS builds and tests                  |
| PR orchestration logic, routing code, or shared runtime/site inputs                                               | Both runtime and website checks                               |

Changes to Action identities, inputs, permissions, or conditions in the PR orchestrator retain full validation. Mixed changes combine the required checks. A missing base revision fails the gate instead of skipping checks. The required **PR checks** result rejects failures and unexpected skips. The PR-only orchestrator does not trigger another native build after merging; a manual **Build and package runtime** run remains available when release artifacts are needed for that exact revision. Actions used for deployment are additionally exercised by the Pages deployment on `main`.

The platform filter applies to pull requests only. Every runtime file must belong to one platform in `scripts/pr_checks.py`. Website checks remain independent. A push to `main` that builds release artifacts and a manual runtime run both build all three bundles. On Apple Silicon, setup checks the existing tools, uses compatible Homebrew installations and installs missing tools. The runner must use the pinned Rust toolchain.

Each runtime platform reports elapsed time and cache status in the Actions summary. Time covers the steps from the start marker to the summary. Linux reports the native engine and Rust release layers from the tested BuildKit record. macOS reports whether the installed engine passed verification or was rebuilt and whether Cargo marked the CLI binary as fresh. Missing evidence appears as `unknown`. Reporting is informational and cannot replace a required check.

For a digest-only change, both the PR and the push to `main` verify the published index and build the root Dockerfile with its default image on each Linux architecture. They check the CLI version, profile catalog, DNS, HTTPS and nonroot JSON export. These runs produce no release artifacts. CI keeps the full build for manual runs, mixed changes and comparisons where the base differs from the first parent.

To update the engine, review and import the required source changes, preserve their notices, and update `vendor/engine/ORIGIN.md`. Regenerate the existing `SHA256SUMS` file list and its hash in `engine.lock`, then update the profile catalog when needed. Build and test all three platform/architecture combinations in CI. Compare network captures with real browsers before claiming a fidelity improvement.

The zlib download tries the upstream GitHub release and then zlib.net. The curl, Brotli and BoringSSL downloads can bypass a failed GitHub archive redirect via direct codeload URLs. These three alternatives still depend on GitHub. Every URL for a given archive must produce the same pinned SHA-256.

The runtime includes build provenance at `/opt/native/engine-build.txt`, plus `engine-origin.md`, `engine-inputs.sha256`, `runtime-libraries.txt`, and `runtime-packages.txt`. Inspect them in a filesystem export or with `docker cp`; the diagnostic image also supports `--entrypoint cat`.

The compiler and test tools run on Debian Bookworm. The separate `runtime-wolfi` stage installs the glibc 2.44 family, GCC 16.2 runtime libraries, CA packages and Wolfi base configuration. The final image copies only the required files into `scratch`. The package script records each installed owner's name, version and APK origin in `runtime-packages.txt`. Both Linux archives use the matching loader in `usr/lib`. Keep its `lib` alias and the additional amd64 `lib64` alias relative to the runtime root.

CI uses one weekly UTC cache generation per run. Each refresh updates runtime packages within the selected release lines independently of the native compiler cache. The base digest and engine inputs are pinned, but package revisions can change. Use the workflow's `runtime_refresh` input or pass `--build-arg RUNTIME_REFRESH=GENERATION` locally for an urgent refresh. Check `runtime-refresh.txt` and compare the package inventories on both architectures. Update the corresponding licenses and scanner mappings when changing package families. A refresh creates a new candidate and leaves existing releases intact.

Both Linux architectures must also pass a final Docker-container DNS/HTTPS check that writes and validates a private bind-mounted JSON file as the host nonroot UID/GID, with numeric UID/GID 65532 as the explicit fallback for root callers. Pin published images by digest when immutable selection is required. The release signature covers the native archives and their SBOMs. Docker images remain separately identified by digest.

### Validation scope

`test-minimal` runs source integrity checks, parser tests, and local HTTP/TLS/HTTP2 integration tests, then repeats the integration tests inside the assembled runtime filesystem with `chroot`. Test tools stay outside the final image. The transfer suite checks sequential order, parallel admission bounds, file pairing, shared cookies, mixed failures, ordered JSON, temporary-storage errors, and bounded export resources. The suite checks all 38 profile names against the compiled engine, the default Chrome profile, explicit/environment precedence, and `--no-impersonate`. Compression checks cover automatic gzip, deflate, Brotli and Zstandard decoding, explicit overrides, header order and values, binary output, and opt-in decoding without a profile. Curl-default comparisons explicitly disable impersonation; default-browser requests are checked separately, including HTTP2. It does not compare browser fingerprints or establish HTTP/3 fidelity. Compatibility assertions use local fixtures; the download workflow also runs one bounded public HTTPS smoke check.

CI runs `CLI=/absolute/path/to/curlimp python3 tests/protocols.py` on each extracted download. This test needs Python with TLS 1.3 and ALPN support and the OpenSSL CLI. It connects only to loopback with an ephemeral certificate. With both HTTP versions available, it checks automatic TLS 1.3 and HTTP/2 negotiation, ordered SETTINGS, the connection window increment and first request priority for every profile and the default. Additional cases exercise a TLS 1.2 server, an HTTP/1.1-only server and the `--http1.1` override.

The expected values in `tests/protocols.py` come from Curlimp 0.5.5. For intentional changes, compare the old and new CLIs on the same fixture, review the affected profile groups and explain the change in the PR. Adding or removing a profile requires updating the baseline. These checks do not compare complete ClientHello messages or real browser traffic.

### HTTP/3 on loopback

CI runs the QUIC fixture in its own step on each extracted CLI. For a focused run, use Python 3.12 on Linux or 3.14 on macOS, the OpenSSL CLI and an absolute path to the executable.

```sh
venv="$(mktemp -d)/http3"
python3 -m venv "$venv"
"$venv/bin/python" -m pip install --only-binary=:all: -r tests/requirements.txt
CLI=/absolute/path/to/curlimp "$venv/bin/python" tests/http3.py
```

The fixture serves HTTP/3 over UDP and HTTPS over TCP on the same local port. It checks the negotiated protocol, response bytes, certificate rejection, and fallback when UDP is dropped. Curlimp 0.5.6 negotiates strict HTTP/3 with 34 of 38 profiles. The other four omit QUIC transport parameters in this test. Review `TCP_FALLBACK_PROFILES` if the engine changes. Confirm both strict and fallback behavior before changing expectations. This test does not measure browser fidelity.

### Optional browser comparison

Run the comparison separately from CI. Use a disposable Linux amd64 container with **no external network**. The fixture uses fresh profiles, a temporary certificate authority and a single loopback origin. Chrome runs without its internal sandbox inside this container. Keep the isolation flags below and mount only the specified test files. Never supply personal profiles or untrusted binaries.

Set `BROWSERS` to the absolute path of a clean directory containing extracted Linux x86-64 builds. The reference run used [Chrome for Testing](https://developer.chrome.com/docs/automation-and-testing/chrome-for-testing) 150.0.7871.124 at `chrome-linux64/chrome` and [Firefox 147.0](https://archive.mozilla.org/pub/firefox/releases/147.0/linux-x86_64/en-US/) at `firefox/firefox`. Verify the downloads before use. Set `CLIENT` to the absolute path of the verified, extracted Linux amd64 bundle containing `curlimp` and `runtime/`.

```sh
docker build --platform linux/amd64 -f docker/Dockerfile.browser -t curlimp:comparison .
for browser in chrome firefox; do
  docker run --rm --init --platform linux/amd64 --network none \
    --cap-drop=ALL --security-opt no-new-privileges --read-only \
    --tmpfs /tmp:rw,nosuid,nodev,size=512m,mode=1777 --shm-size=256m --pids-limit=300 \
    -v "${BROWSERS:?}:/browsers:ro" -v "${CLIENT:?}:/client:ro" \
    -v "$PWD/tests/browser_comparison.py:/comparison.py:ro" \
    curlimp:comparison "$browser" || exit 1
done
```

The script requires a profile matching the browser family and major version. It observes three fresh processes per client. It reads the first navigation on the server with CPython's OpenSSL message callback, dpkt and hyper-h2. It ignores [GREASE values](https://www.rfc-editor.org/rfc/rfc8701.html) in numeric lists and compares header names without values. JSON reports stable matches, differences and within-client variation. A successful exit means the captures completed. It does not imply equality. See the [measured limits](https://juanfontes.github.io/curlimp/docs/compatibility/#browser-comparison).

## Validate your change

Run checks for the code you changed and its directly affected dependencies. Documentation-only edits need a diff and link review. Do not rebuild the engine or run unrelated application tests for documentation changes.

For source verification helpers, use the focused checks below. They use temporary files and do not download engine sources:

```sh
python3 tests/vendor_engine.py
python3 tests/source_download.py
sh -n scripts/prepare-engine.sh scripts/build-engine.sh scripts/fetch-verified.sh scripts/package-minimal.sh
```

For CLI, native engine, or runtime-packaging changes, select the relevant integration checks. The `test-minimal` target above validates the assembled runtime; engine and packaging changes also need an actual-container DNS/HTTPS smoke check. Validate all published platform/architecture combinations before a release. Distinguish functional compatibility checks from comparisons with real-browser network captures.

## Submit a pull request

Explain the problem, the resulting behavior, affected platforms or profiles, and the checks you ran. Include known limitations or checks you could not run. Keep generated binaries, runtime exports, local configuration, credentials, and session notes out of commits. Check the staged diff before submitting.

The root [LICENSE](LICENSE) covers original project code; [NOTICE](NOTICE) points to incorporated components and their notices. The profile catalog in `src/profiles.txt` is a CLI build input, while the native definitions contain the settings. Keep both synchronized when profiles change. The website generates its profile catalog from `src/profiles.txt`; update the Docker Hub profile table and any profile counts or examples in the README and documentation as needed.
