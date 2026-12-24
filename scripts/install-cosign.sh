#!/bin/sh
# Pinned Linux amd64 tool for the two isolated release jobs.
set -eu
bin="$RUNNER_TEMP/release-tools"
mkdir -p "$bin"
curl --fail --silent --show-error --location --retry 3 --connect-timeout 10 --max-time 120 \
  https://github.com/sigstore/cosign/releases/download/v3.1.7/cosign-linux-amd64 \
  --output "$bin/cosign"
echo "51c91de4d1a42872db0067b48518175e8cb08f6c1d53c21bdc8cb1c552f53afe  $bin/cosign" | sha256sum --check -
chmod +x "$bin/cosign"
echo "$bin" >> "$GITHUB_PATH"
