#!/usr/bin/env bash
# Installs this repo's skills into ~/.agents/skills (Vibe, Claude Code, Codex, Antigravity on Linux/macOS).
# Usage: ./install.sh [target-dir ...]
set -euo pipefail

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRC="$REPO_DIR/skills"
STAMP="$(date +%Y%m%d-%H%M%S)"

if [[ ! -d "$SRC" ]]; then
  echo "error: $SRC not found" >&2
  exit 1
fi

TARGETS=("$@")
if [[ ${#TARGETS[@]} -eq 0 ]]; then
  TARGETS=("$HOME/.agents/skills")
fi

mapfile -t SKILLS < <(find "$SRC" -mindepth 1 -maxdepth 1 -type d -printf '%f\n' | sort)
echo "found ${#SKILLS[@]} skills"

for dest in "${TARGETS[@]}"; do
  mkdir -p "$dest"
  backup="$dest/_backup-$STAMP"
  for name in "${SKILLS[@]}"; do
    if [[ -e "$dest/$name" ]]; then
      mkdir -p "$backup"
      mv "$dest/$name" "$backup/$name"
    fi
    cp -R "$SRC/$name" "$dest/$name"
    [[ -f "$dest/$name/SKILL.md" ]] || { echo "error: copy failed for $name" >&2; exit 1; }
  done
  echo "installed ${#SKILLS[@]} skills -> $dest"
  [[ -d "$backup" ]] && echo "  previous versions backed up in $backup"
done
