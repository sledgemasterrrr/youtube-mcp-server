#!/bin/sh
set -eu
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
curl --fail --silent --show-error --location --proto '=https' --max-time 90 \
  https://github.com/gitleaks/gitleaks/releases/download/v8.28.0/gitleaks_8.28.0_linux_x64.tar.gz -o "$tmp/scanner.tgz"
echo "a65b5253807a68ac0cafa4414031fd740aeb55f54fb7e55f386acb52e6a840eb  $tmp/scanner.tgz" | sha256sum -c -
tar -xzf "$tmp/scanner.tgz" -C "$tmp" gitleaks
"$tmp/gitleaks" dir --redact --no-banner .
