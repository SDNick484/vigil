#!/bin/sh
# Spike D demo: hand a tiny task to a real agy worker and answer its request yourself.
# It costs a few thousand Antigravity tokens. Needs: agy signed in, git, python3.
# Contained when bwrap is on PATH or SPIKE_BWRAP names it; otherwise every command asks you.
# Usage: sh spikes/d/demo.sh
set -eu
here=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
SPIKE_ROOT=${SPIKE_ROOT:-$(mktemp -d "${TMPDIR:-/tmp}/vigil-spike-d-demo.XXXXXX")}
export SPIKE_ROOT
repo=$SPIKE_ROOT/vigil-spike-d-demo-repo
level=none
if [ -n "${SPIKE_BWRAP:-}" ] || command -v bwrap >/dev/null 2>&1; then level=private; fi
if [ ! -d "$repo" ]; then
    git init -q -b main "$repo"
    git -C "$repo" config user.name "Example Owner"
    git -C "$repo" config user.email owner@example.com
    printf '# demo\n' > "$repo/README.md"
    git -C "$repo" add README.md
    git -C "$repo" commit -qm "demo"
fi
echo "Containment: $level. Files are under $SPIKE_ROOT"
out=$SPIKE_ROOT/demo.out
echo 'Run exactly this command once: uname -sr
Then write its output into the file KERNEL.txt with your file tool, run git add KERNEL.txt, and
run git commit -m "docs: record the kernel".' |
    python3 "$here/delegate.py" run --repo "$repo" --kind other --containment "$level" \
        --approval-timeout 300 > "$out" 2> "$out.err" &
runner=$!
trap 'kill "$runner" 2>/dev/null || true' INT TERM
seen=" "
while kill -0 "$runner" 2>/dev/null; do
    for request in "$SPIKE_ROOT"/state/*/requests/*.json; do
        [ -e "$request" ] || continue
        case $seen in *" $request "*) continue ;; esac
        [ -e "${request%.json}.answer" ] && continue
        seen="$seen$request "
        id=$(basename "$(dirname "$(dirname "$request")")")
        number=$(basename "$request" .json)
        echo
        echo "The worker asks (request $number):"
        cat "$request"
        printf 'allow or deny? '
        read -r word
        [ "$word" = allow ] || word=deny
        python3 "$here/delegate.py" answer "$id" "$number" "$word"
        echo "Answered: $word"
    done
    sleep 1
done
echo
cat "$out"
echo "Remove everything with: rm -r $SPIKE_ROOT"
