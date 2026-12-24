# Vendored native engine build inputs

Imported native engine baseline: **2.2.3**.
Source revision: `6e8f87760a4dd96771e96fc9d55440dcd8845243`.

The source archive was verified with SHA-256:
`861dcba65752c3408b1ce23e4ac9861b330f544d67e77e3c9bc47f897839b129`.
The snapshot is incorporated directly in this project.

The imported subset contains CMakeLists.txt, Makefile, LICENSE, three CMake
helpers, the libidn2 preparation script, and five dependency patches. All 12
imported files were initially byte-for-byte copies. Executable permissions are preserved.
Browser profile definitions are included in patches/curl.patch. The Rust CLI
uses its own profile-name catalog and does not need the upstream CLI wrappers,
CI workflows, documentation, or test harness, which are not imported here.

The original MIT notice is preserved in LICENSE. The build downloads curl,
BoringSSL, and the other native dependencies from their respective source hosts;
those full dependency trees are not included in this directory. Their license
notices are collected during compilation and shipped with the runtime.

SHA256SUMS lists this document and every imported file. Its SHA-256 is pinned in
the root engine.lock. Update both when intentionally changing the snapshot,
and record the origin of any replacement files. The import revision describes
the baseline; it does not replace the file checksums.

## Local maintenance in Curlimp 0.3.1

- Rebase the curl impersonation patch onto the official `curl-8_23_0` tag,
  preserving upstream security fixes and the existing browser profile definitions.
- Update the pinned curl archive and build libpsl 0.23.3 statically with its
  bundled Public Suffix List. Require PSL support in native feature checks.
- Collect libpsl, Chromium DAFSA, and Public Suffix List source notices with
  the other dependency licenses.

These local changes are covered by the current manifest; the baseline revision
above remains historical provenance, not the version of every dependency.

## Local maintenance in Curlimp 0.5.3

- Rebase the existing curl patch on the official `curl-8_24_0` tag
  (`e84766b621302deca6061aa5687a24e73bfaabbe`). Retain the profile
  definitions and use the upstream header ownership, TLS verification,
  connection filter and WebSocket masking implementations.
- Pin the unmodified c-ares 1.34.9 source archive from the upstream GitHub
  release. See the project security policy for the reviewed DNS advisory.

## Source download maintenance

- Try the upstream zlib GitHub release and the zlib.net archive in order.
- Add direct GitHub codeload URLs for the existing curl and Brotli tags
  and BoringSSL commit as a fallback for the archive redirects.
- Each source still requires the original pinned SHA-256. No dependency
  version, source hash, or patch changed in this update.

## Local maintenance in Curlimp 0.5.4

- Pin [Brotli 1.2.1](https://github.com/google/brotli/releases/tag/v1.2.1)
  (`db24a98aed38a16de78cc05ca15cdd8dc2a0d92d`) for the decoder fix in
  CVE-2026-111497. Both archive URLs returned identical bytes. The existing
  compiler attribute patch applies unchanged.
- Pin the official [Zstandard 1.6.0](https://github.com/meta/zstd/releases/tag/v1.6.0)
  release archive for the streaming decompression fix in CVE-2026-124851.
  Its SHA-256 matches the upstream release asset digest.

## Compression and IDN dependency updates

- Pin [zlib 1.4](https://github.com/madler/zlib/releases/tag/v1.4). The release
  archive and the zlib.net fallback have the same SHA-256. Align the Windows
  static library filename with the upstream change. Linux and macOS use libz.a.
- Update the Linux GNU libidn2 pin and preparation defaults to 2.3.8.
  The GNU and Berkeley archives match the upstream release checksum.
  Apple Silicon builds continue to use AppleIDN.
- Keep all imported patch bytes unchanged.
