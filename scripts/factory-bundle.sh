#!/usr/bin/env bash
# Build the trusted launcher snapshot from the current checkout. No credentials.
set -euo pipefail
if [[ $(uname) == Darwin ]]; then export PATH="/usr/bin:$PATH"; fi
out=${1:?supply an output directory}
mkdir -p "$out"
rev=$(git rev-parse HEAD)
sources=('app/*.py' 'web/src/*.js' 'web/src/*.jsx' 'web/src/*.css' 'tests/*.py' 'web/e2e/*.js')
extras=(AGENTS.md 'docs/engineering/*.md' '.agents/skills/*/SKILL.md' 'factory/*.py' factory/stages.json)
if [[ ${2:-} == --gitops ]]; then
  # The separately deployed Automation Server must not invalidate waiting runs.
  extras+=(':(exclude)factory/automation/**')
  # Ignore unrelated merges so they do not interrupt a waiting Jira run.
  rev=$(git log -1 --format=%H -- "${sources[@]}" "${extras[@]}" factory/pyproject.toml factory/uv.lock)
  git cat-file -e "$rev:factory/launcher.py"
  git archive "$rev" -- "${sources[@]}" "${extras[@]}" | gzip -n > "$out/source.tar.gz"
fi
uv export --project factory --frozen --no-header --no-dev --no-emit-project -o "$out/requirements.txt" >/dev/null
# pip evaluates Darwin kernel markers even on Linux and rejects k3s kernel strings.
awk '/^[a-zA-Z0-9]/ {omit=($0 ~ /^pyobjc(-|==)/)} !omit' "$out/requirements.txt" > "$out/linux.txt"
mv "$out/linux.txt" "$out/requirements.txt"
printf '%s' "$rev" > "$out/revision"
if [[ ${2:-} == --gitops ]]; then exit 0; fi
git archive "$rev" -- "${sources[@]}" > "$out/source.tar"
COPYFILE_DISABLE=1 tar -rf "$out/source.tar" AGENTS.md docs/engineering/*.md .agents/skills/*/SKILL.md factory/*.py factory/stages.json
gzip -cn "$out/source.tar" > "$out/source.tar.gz"
kubectl create configmap factory-bundle --namespace software-factory --dry-run=client \
 --from-file="$out/source.tar.gz" --from-file="$out/revision" --from-file="$out/requirements.txt" -o yaml
