#!/usr/bin/env bash
# Check an isolated copy without resolving unrelated sibling checkouts.
set -euo pipefail
cd "$(dirname "$0")/.."
stage=$(mktemp -d)
trap 'rm -rf "$stage"' EXIT
git archive HEAD | tar -x -C "$stage"
cd "$stage"
# Each sibling dependency also declares its registry version.
sed -i -E 's/, path = "\.\.\/[^"]+"//g' Cargo.toml
if grep -q 'path = "\.\./' Cargo.toml; then
  echo "Found a dependency without a registry version" >&2
  exit 1
fi
if [[ -n "${LEDGER_SOURCE:-}" ]]; then
  printf '\n[patch.crates-io]\nclaim-ledger = { path = "%s" }\n' "$LEDGER_SOURCE" >> Cargo.toml
fi
case "${1:-}" in
  minimal) cargo test --lib --no-default-features --features hnsw,claim-integration ;;
  full) cargo check && cargo test --lib ;;
  release)
    test -z "${LEDGER_SOURCE:-}"
    cargo publish --dry-run
    ;;
  *) exit 2 ;;
esac
