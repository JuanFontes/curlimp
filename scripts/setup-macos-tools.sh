#!/bin/bash
# Prepare the native macOS CI runner without upgrading working tools.
set -euo pipefail

if [[ $(uname -s) != Darwin || $(uname -m) != arm64 ]]; then
  echo 'Native macOS arm64 is required' >&2
  exit 1
fi
: "${RUSTUP_TOOLCHAIN:?Set the pinned Rust version}" "${GITHUB_PATH:?Missing Actions path file}"

usable() {
  local version
  case "$1" in
    cmake)
      version=$(cmake --version) &&
        [[ $version =~ ^cmake\ version\ ([0-9]+)\.([0-9]+) ]] &&
        (( BASH_REMATCH[1] > 3 || (BASH_REMATCH[1] == 3 && BASH_REMATCH[2] >= 20) ))
      ;;
    ninja) ninja --version >/dev/null ;;
    go) version=$(go version) && [[ $version == 'go version go'*' darwin/arm64' ]] ;;
    nghttp2) version=$(nghttpd --help) && [[ $version == *--echo-upload* ]] ;;
    openssl@3) version=$(openssl version) && [[ $version == 'OpenSSL 3.'* ]] ;;
  esac
}

formulae=(cmake ninja go nghttp2 openssl@3)
missing=()
for formula in "${formulae[@]}"; do
  if ! usable "$formula" 2>/dev/null; then
    # Keg-only tools can already be installed but absent from PATH.
    bin="$(brew --prefix "$formula")/bin"
    export PATH="$bin:$PATH"
    printf '%s\n' "$bin" >> "$GITHUB_PATH"
    usable "$formula" 2>/dev/null || missing+=("$formula")
  fi
done
if (( ${#missing[@]} )); then
  printf 'Installing missing or incompatible tools: %s\n' "${missing[*]}"
  brew install "${missing[@]}"
  hash -r
  for formula in "${formulae[@]}"; do
    usable "$formula" || { echo "Unusable build or test tool: $formula" >&2; exit 1; }
  done
else
  echo 'All required build and test tools are available.'
fi

if ! rustup which --toolchain "$RUSTUP_TOOLCHAIN" rustc >/dev/null 2>&1 ||
   ! rustup which --toolchain "$RUSTUP_TOOLCHAIN" cargo >/dev/null 2>&1; then
  rustup toolchain install "$RUSTUP_TOOLCHAIN" --profile minimal
else
  echo "Reusing Rust $RUSTUP_TOOLCHAIN."
fi
for tool in rustc cargo; do
  version=$("$tool" --version)
  if [[ $version != "$tool $RUSTUP_TOOLCHAIN "* ]]; then
    echo "Expected $tool $RUSTUP_TOOLCHAIN, got $version" >&2
    exit 1
  fi
done
