---
layout: ../../layouts/Doc.astro
title: 'Compatibility and known limits'
description: "Understand curlimp's curl option subset, multiple-URL behavior, supported operating systems and the limits of local browser and HTTP/3 checks."
slug: compatibility
section: Under the hood
lead: 'Know what is implemented, what is tested and what still needs evidence.'
---

## A curl-style interface, with a defined scope

The CLI accepts a documented subset of familiar curl flags. It is not a complete drop-in replacement for every curl script. Unknown flags and write-out variables fail explicitly.

| Supported                                              | Not implemented                                  |
| ------------------------------------------------------ | ------------------------------------------------ |
| Multiple HTTP(S) URLs, sequential or parallel          | `--next`, URL globbing, per-URL profiles         |
| Methods, headers, JSON, form and binary request bodies | Multipart forms, streaming uploads               |
| Redirects, timeouts, explicit proxy and CA options     | Automatic retry and additional parallel controls |
| Basic authentication, cookies and cookie jars          | Interactive password prompts and `.netrc`        |
| Body/header output and listed write-out variables      | Every curl output variable, `-O`, progress meter |
| CLI flags and documented environment defaults          | `.curlrc` and `--config` files                   |

One profile and one set of request options apply to all URLs. `--parallel` enables concurrency; without it, requests run sequentially. See [multiple URLs](../multiple-urls/) for ordinal `-o` destinations and per-transfer errors.

## Defaults differ from ordinary curl

The release selects Chrome 150 by default and automatically decodes compressed responses while a profile is active. `--impersonate` selects a browser; `--no-impersonate` disables profiles. Without a profile, decoding is opt-in with `--compressed`.

`--no-impersonate` still uses the project's modified engine. It does not promise the same TLS fingerprint as your system curl.

## Platform support

Docker images support Linux amd64 and arm64. Release CI targets Ubuntu 24.04 for both native architectures. Native macOS Apple Silicon support is experimental; release CI targets macOS 15, and binaries are signed ad hoc and not notarized.

The [Homebrew tap](../installation/#homebrew) installs the same native releases on Linux amd64/arm64 and macOS Apple Silicon. It includes Zsh completion and supports updates and uninstall through Homebrew. The same platform limitations apply.

There are no native Windows or Intel Mac packages. The minimum macOS deployment target and the availability of a Linux loader are not proof of compatibility with every older OS or distribution.

## What release CI checks

- Argument parsing, multiple-URL output pairing, concurrency bounds, ordered JSON exports, and explicit unsupported-option errors.
- The catalog against the compiled engine and profile/default precedence.
- Local HTTP, TLS and HTTP/2 transfers, redirects and output behavior.
- [HTTP/3 negotiation and TCP fallback](../networking/#inspect-the-negotiated-http-version) against a loopback QUIC server, including known profile limitations.
- Compression defaults and overrides, request headers and binary response preservation.
- CA overrides and execution of extracted native bundles.
- Linux runtime filesystem packaging and bounded public HTTPS checks.

## Browser comparison

A separate offline test compared the Linux amd64 Curlimp 0.5.6 package with two headless Linux browsers under amd64 emulation. Each client made three fresh connections to a loopback server. All negotiated TLS 1.3 and HTTP/2.

| Browser                           | Profile      | Observations                                                                                                                          |
| --------------------------------- | ------------ | ------------------------------------------------------------------------------------------------------------------------------------- |
| Chrome for Testing 150.0.7871.124 | `chrome150`  | The TLS extension sets differed. Extension order varied on both sides. The same regular header names appeared in different sequences. |
| Firefox 147.0                     | `firefox147` | All 14 selected fields matched in these samples.                                                                                      |

Both pairs agreed on the offered cipher suites, TLS versions, groups, signature algorithms and ALPN list. The HTTP/2 SETTINGS, connection window increment, initial request priority and pseudo-header order also matched.

The [comparison procedure](https://github.com/JuanFontes/curlimp/blob/main/CONTRIBUTING.md#optional-browser-comparison) excludes GREASE identifiers, header values, the contents of many TLS extensions, session reuse and timing. These observations cover only the first request and the two builds above. They cannot establish complete browser fingerprint equivalence or HTTP/3 browser fidelity.

No claim of undetectability, bot-protection bypass, universal site compatibility or improved performance is made.

## It is not a browser runtime

The client does not render pages, execute JavaScript, manage DOM state or local storage, complete interactive login flows, or solve browser challenges. A browser profile changes network settings; it does not add those capabilities.

## Packaging boundaries

Native downloads contain multiple files and must stay together. Request bodies are buffered. Ordinary response output and TXT exports stream. [JSON exports](../response-exports/) use private temporary storage with a 64 MiB limit per response and have explicit output-option conflicts.

Starting with 0.5.4, the [signed checksum manifest](../installation/#verify-signed-downloads) covers the native archives and their CycloneDX inventories. The signature does not cover Docker images or provide Apple notarization. The inventories record native inputs and bundled runtime packages. They exclude build tools and host libraries. The full build environment is not locked for byte-identical builds.

Version 0.4.0 removes `okhttp4_android` and the native `okhttp4` alias. Invalid profile selection is rejected before response or header files are opened. A successful HTTP 304 with no selected response bytes preserves an existing `-o` file rather than truncating it. `-I` chooses HEAD; later `--no-include` can omit headers while retaining HEAD, including in exports. Multiple stdin readers are consumed in argument order, even when a later `-w` supersedes an earlier one. Shared request inputs are prepared once; active uploads still use buffered native copies.

Supported `-u`/`-U` command-line credential forms are masked in the process argument area after startup on shipped Linux and macOS builds. That does not erase shell history and cannot eliminate every observation race. Avoid putting real credentials in shared commands or diagnostics.

For a reproducible bug report, include a sanitized command, release version, OS/architecture, profile, expected result and actual stderr/exit code. See [networking and diagnostics](../networking/).
