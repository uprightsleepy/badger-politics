#!/usr/bin/env bash
# Run under Linux / WSL. Never dispatch Actions, use cloud storage, or deploy.
set -euo pipefail
umask 077
case "${1:-}:$#" in
  --ci:1|--verify-seed:1|--run:1|--finance:1|--legistar:1) ;;
  --build-local:2) [[ $2 =~ ^[0-9]+$ && -d /state && -f /history.sqlite && -d /out ]] || {
      echo "Use run-docker.ps1 -Mode build-local -RunId ID" >&2; exit 2; } ;;
  --build-state:2) [[ $2 =~ ^[0-9]+$ && -d /state && -d /out ]] || {
      echo "Use run-docker.ps1 -Mode build-state -RunId ID" >&2; exit 2; } ;;
  --resume-run:2|--resume-legistar:2|--collect-available:2|--finance:2) [[ $2 =~ ^[0-9]+$ ]] || { echo "Expected a numeric run ID" >&2; exit 2; } ;;
  *) echo "Usage: bash pipeline/run-local.sh --ci | --legistar | --verify-seed | --run | --finance [ID] | --resume-run ID | --resume-legistar ID | --collect-available ID" >&2
     exit 2 ;;
esac
cd "$(dirname "$0")/.."
repo=$PWD
seed="$repo/.private/nightly-seed/manifest-upload.json"
vendor=pipeline/vendor/openstates-scrapers
export PATH="$HOME/.local/bin:$PATH"
export -n GITHUB_TOKEN GH_TOKEN COURTLISTENER_TOKEN
unset PYTHONPATH PYTHONHOME VIRTUAL_ENV UV_PROJECT_ENVIRONMENT SOURCE_POLICY_REPORT
command -v uv >/dev/null || { echo "Install uv inside Linux / WSL first" >&2; exit 1; }

# Work on the Linux filesystem. Keep the Windows venv, SQLite and vendor tree untouched.
work=$(mktemp -d "$HOME/.badger-nightly.XXXXXXXX")
trap 'rm -rf -- "$work"' EXIT
# Python tests read district geometry, election dates and person slugs from the site.
git ls-files -z --cached --others --exclude-standard -- pipeline .github site/package.json site/public/data site/src/data \
  | tar --null --verbatim-files-from --no-recursion -T - -cf - | tar -xf - -C "$work"
cd "$work/pipeline"
if [[ $1 == --build-local || $1 == --build-state ]]; then
  venv=$HOME/.venv
else
  uv sync --locked --python 3.11
  venv=$PWD/.venv
fi
python=$venv/bin/python
if [[ $1 == --legistar ]]; then
  "$python" check_legistar.py
  exit
fi
if [[ $1 == --verify-seed ]]; then
  "$python" -m nightly.local --verify-seed --seed "$seed"
  exit
fi

if [[ $1 == --ci ]]; then
  (cd "$repo" && bash .github/scripts/check-secrets.sh)
else
  pin=$(git -C "$repo" rev-parse "HEAD:$vendor")
  mkdir -p "$work/$vendor"
  git -C "$repo/$vendor" archive "$pin" | tar -xf - -C "$work/$vendor"
fi

"$venv/bin/ruff" check .
if [[ $1 == --ci ]]; then
  # Known advisories against the locked dependency sets; the registry is the only network use.
  uv export --frozen --no-emit-project --format requirements-txt > "$work/requirements.txt"
  "$venv/bin/pip-audit" --no-deps --disable-pip --strict -r "$work/requirements.txt"
fi
# Fixture stores must not inherit the real Docker worker's ownership registration.
env -u BADGER_LOCAL_WORKER "$python" -m pytest -q
"$python" check_workflows.py ../.github/workflows
mkdir -p ../data
"$python" -c 'import pathlib, sqlite3
with sqlite3.connect("../data/wi.sqlite") as db:
    db.executescript(pathlib.Path("importer/schema.sql").read_text(encoding="utf-8"))'
if [[ $1 == --ci ]]; then
  # Keep the Python test inputs identical to run and resume until those checks pass.
  (cd "$repo" && git ls-files -z --cached --others --exclude-standard -- site infra firebase.json \
    | tar --null --verbatim-files-from --no-recursion -T - -cf - | tar -xf - -C "$work")
  (cd ../infra && tofu init -backend=false && tofu validate && tofu fmt -check -recursive)
  cd ../site
  npm ci --ignore-scripts
  npm audit --package-lock-only --ignore-scripts --audit-level=moderate
  npm rebuild better-sqlite3 --build-from-source
  ASTRO_TELEMETRY_DISABLED=1 node_modules/.bin/astro check --minimumSeverity error
  for script in scripts/*.mjs scripts/lib/*.mjs scripts/tests/*.mjs; do node --check "$script"; done
  BROWSER_PATH="${BROWSER_PATH:-/usr/bin/google-chrome}" npm run test:harness
  exit
fi

if [[ $1 == --build-local ]]; then
  "$python" build_local.py --pin "$pin" "$@"
  exit
fi
if [[ $1 == --build-state ]]; then
  "$python" -m nightly.rebuild --pin "$pin" "$@"
  exit
fi
if [[ $1 == --resume-legistar || $1 == --collect-available ]]; then
  # The legislature checkpoint is mandatory. No upstream scraper installation is needed.
  "$python" resume_legistar.py --pin "$pin" "$@"
  exit
fi
"$python" -m nightly.export_scraper_lock "$work/$vendor/poetry.lock" > "$work/requirements.txt"
uv venv --python 3.11 "$work/scraper-venv"
uv pip sync --python "$work/scraper-venv/bin/python" --require-hashes "$work/requirements.txt"
export PATH="$work/scraper-venv/bin:$PATH"
export GITHUB_TOKEN COURTLISTENER_TOKEN
"$python" -m nightly.local --seed "$seed" --pin "$pin" "$@"
