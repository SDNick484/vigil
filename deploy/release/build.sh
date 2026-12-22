#!/bin/sh
# Build one release of the hub for ha-deploy's release mode (deploy/app.toml names this as `build`).
#
# ha-deploy runs it as the unprivileged deploy-build user, in a read-only export of the commit,
# with only PATH, HOME, HADEPLOY_OUT, and HADEPLOY_SHA set. Everything the hub needs to run goes
# into $HADEPLOY_OUT, which ha-deploy installs as /opt/vigil/releases/<sha>, owned by root, and
# stamps with COMMIT (what /healthz reports).
#
# The release has to work from a different path than it was built in:
#   - `venv --copies`: a default venv links bin/python3 to /usr/bin/python3, a link that leaves
#     the tree, which ha-deploy refuses.
#   - the init script starts `python -m vigil`, never venv/bin/vigil: that script's first line is
#     the interpreter's build-time path.
set -eu
: "${HADEPLOY_OUT:?run by ha-deploy, or set HADEPLOY_OUT to an empty directory}"

python3 -c 'import sys; sys.exit(sys.version_info < (3, 14))' || {
    echo "build.sh: vigil needs Python 3.14 or newer, and this is $(python3 --version)" >&2
    exit 1
}

# The export is read-only, and a build may write beside the sources: build from a copy.
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cp -R . "$work/src"

# Bytecode is normally tied to its source's modification time, which ha-deploy's copy of the
# release does not keep, and the hub's user cannot write a new one: every start would compile
# everything again. With this set, Python ties bytecode to the source's content instead. The value
# only has to be a date a zip file can hold (1980-01-01).
export SOURCE_DATE_EPOCH=315532800

python3 -m venv --copies "$HADEPLOY_OUT/venv"
"$HADEPLOY_OUT/venv/bin/python" -m pip install --quiet --disable-pip-version-check \
    --no-cache-dir "$work/src"
