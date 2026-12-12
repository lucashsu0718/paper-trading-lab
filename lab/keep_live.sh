#!/usr/bin/env bash
# Each deploy replaces the whole site, so put back the live files that other jobs wrote.
base="https://${GITHUB_REPOSITORY_OWNER}.github.io/${GITHUB_REPOSITORY#*/}/data"
for f in live.json crypto_live.json; do
  if [ ! -f "docs/data/$f" ]; then
    curl -fsSL --max-time 20 "$base/$f" -o "docs/data/$f" 2>/dev/null || rm -f "docs/data/$f"
  fi
done
ls docs/data
