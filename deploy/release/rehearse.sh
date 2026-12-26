#!/bin/sh
# CI: rehearse ha-deploy's release mode against this repository, with the real deployer, in a
# throwaway Alpine container of the deploy host's release.
#
#   docker run --rm -v "$PWD":/src:ro alpine:3.24 sh /src/deploy/release/rehearse.sh
#
# It installs ha-deploy (pinned below), installs the hub the plain way (deploy/alpine/install.sh)
# from the commit before the one under test (P), with a marker in the config, a token file, a
# marker in the data, and a session pushed by a machine, and then:
#   1. adopts it into release mode at the commit under test (A): the build runs unprivileged, the
#      service restarts from /opt/vigil/releases/A, and /healthz reports A
#   2. deploys a second commit (B) and sees /healthz report B
#   3. deploys a commit that cannot start (C) and sees the deployer put B back by itself
#   4. sees install.sh refuse, and the release start without what install.sh left behind
#   5. goes back to the plain install as the README says, upgrades that to A with install.sh, and
#      then returns to ha-deploy
#   6. rebuilds the running release, as the README says to when Alpine's Python has moved on
# After every step the config, the token, and the data must be byte for byte what they were, with
# the same owners and modes. Prints "ALL OK" last. It tests the commit that is checked out (HEAD),
# not uncommitted changes. What it cannot show: OpenRC as PID 1, the real config and data, and the
# proxy in front.
set -eu

# The ha-deploy commit this was written against. Bump it with the contract.
HA_DEPLOY_REPO=https://github.com/SDNick484/ha-deploy
HA_DEPLOY_SHA=6506e141c1c964bdfbd9c1c831830609f5f2e29e

ID=vigil
DEST=/opt/vigil
ETC=/etc/vigil
DATA=/var/lib/vigil
HUB=http://127.0.0.1:7787
CHECKOUT=/srv/apps/vigil
ORIGIN=/srv/origin/vigil.git
WORK=/srv/origin/work
STATE=/var/lib/ha-deploy-status/$ID.json

step() { printf '\n==== %s\n' "$*"; }
ok() { printf 'ok: %s\n' "$*"; }
dump() {
    # The log names are fixed by the deployer (timestamps), so ls is safe here.
    # shellcheck disable=SC2012
    for f in $(ls -t /var/log/ha-deploy/$ID/*.log 2>/dev/null | head -n 2); do
        printf '\n---- %s\n' "$f"
        tail -n 60 "$f"
    done
    for f in /var/log/vigil.log "$STATE"; do
        [ -f "$f" ] || continue
        printf '\n---- %s\n' "$f"
        tail -n 40 "$f"
    done
}
fail() {
    printf '\nFAIL: %s\n' "$*" >&2
    echo "::error title=Release rehearsal failed::$*"
    dump
    exit 1
}

as_deploy() { su -s /bin/sh deploy -c "cd / && $*"; }
git_deploy() { as_deploy "git -c user.name=Rehearsal -c user.email=rehearsal@example.com $*"; }
state() {
    python3 -c 'import json, sys; print(json.load(open(sys.argv[1])).get(sys.argv[2]))' "$STATE" "$1"
}

health_commit() {
    curl -s -m 5 "$HUB/healthz" 2>/dev/null |
        python3 -c 'import json, sys; print(json.load(sys.stdin).get("commit", ""))' 2>/dev/null ||
        true
}
# rc-service returns before the hub listens, so ask until it answers with the commit.
wait_commit() {
    for _ in $(seq 100); do
        [ "$(health_commit)" = "$1" ] && return 0
        sleep 0.2
    done
    return 1
}
# The interpreter the hub was started with, as its user, from /proc (busybox ps cuts long command
# lines short). supervise-daemon's own command line holds the same arguments, but not first.
hub_exe() {
    for d in /proc/[0-9]*; do
        line=$(tr '\0' ' ' 2>/dev/null <"$d/cmdline") || continue
        case $line in
            "$DEST"/*/python*" serve "*) echo "$(stat -c %U "$d") ${line%% *}" ;;
        esac
    done
}

# Every file and folder of the config and the data: owner, mode, and content.
kept() {
    find $ETC $DATA -exec stat -c '%n %U:%G %a' {} + | sort
    find $ETC $DATA -type f -exec sha256sum {} + | sort
}

# The hub runs commit $1 from $2, and nothing of the owner's has changed.
expect() {
    wait_commit "$1" || fail "$3: /healthz reports '$(health_commit)', expected $1"
    [ "$(hub_exe)" = "vigil $2/venv/bin/python" ] || fail "$3: the hub runs as '$(hub_exe)', expected $2"
    kept >/tmp/kept.now
    diff /tmp/kept.before /tmp/kept.now || fail "$3: the config or the data changed"
    curl -s -m 5 "$HUB/api/v1/sessions" | grep -q 'rehearsal session' ||
        fail "$3: the hub does not list the pushed session"
    for path in / /static/vigil.css; do
        curl -s -f -m 5 -o /dev/null "$HUB$path" || fail "$3: $path does not load"
    done
}

step "What the host already has: OpenRC, git, curl"
apk add --no-cache openrc git curl python3 >/dev/null
# OpenRC in a container: it needs to believe it has booted, and that the network (which the
# service needs) is provided by the host.
printf 'rc_sys="docker"\nrc_provide="loopback net"\n' >>/etc/rc.conf
mkdir -p /run/openrc /etc/logrotate.d
touch /run/openrc/softlevel

step "ha-deploy at $HA_DEPLOY_SHA"
git clone -q "$HA_DEPLOY_REPO" /tmp/ha-deploy
git -C /tmp/ha-deploy -c advice.detachedHead=false checkout -q "$HA_DEPLOY_SHA"
sh /tmp/ha-deploy/install.sh >/tmp/ha-deploy-install.log 2>&1 || {
    cat /tmp/ha-deploy-install.log
    fail "ha-deploy's install.sh failed"
}
# ha-deploy brings pip for itself. Without it, the build shows that python3, the one package
# deploy/app.toml names, is enough.
apk del py3-pip >/dev/null

step "The repository: P comes before A, the commit under test; B is a good change, C cannot start"
A=$(git -c safe.directory=/src -C /src rev-parse HEAD)
# On main, and for a pull request's merge commit, the first parent is the main before it.
P=$(git -c safe.directory=/src -C /src rev-parse --verify 'HEAD^1') ||
    fail "/src does not hold the commit before HEAD (a shallow clone?)"
install -d -o deploy -g deploy /srv/origin
git -c safe.directory='*' clone -q --bare file:///src "$ORIGIN"
# Without this a push leaves `git maintenance` running in the background, and the clone below, which
# links the origin's files, fails when one of them changes meanwhile.
git -C "$ORIGIN" config receive.autogc false
chown -R deploy:deploy "$ORIGIN"
git_deploy "clone -q $ORIGIN $WORK"
git_deploy "-C $WORK checkout -q -B main $A"
as_deploy "echo '# rehearsal: release B' >>$WORK/src/vigil/__init__.py"
git_deploy "-C $WORK commit -q -am B"
B=$(as_deploy "git -C $WORK rev-parse HEAD")
as_deploy "echo 'raise SystemExit(\"rehearsal: release C cannot start\")' >$WORK/src/vigil/__main__.py"
# C never answers, so the deployer waits C's whole limit: make that a short one.
as_deploy "sed -i 's/^health_timeout_s = .*/health_timeout_s = 15/' $WORK/deploy/app.toml"
git_deploy "-C $WORK commit -q -am C"
C=$(as_deploy "git -C $WORK rev-parse HEAD")
git_deploy "-C $WORK push -q -f $ORIGIN $A:refs/heads/main"
git_deploy "clone -q -b main $ORIGIN $CHECKOUT"
echo "P=$P A=$A B=$B C=$C"

step "0. the plain install (install.sh), running, with markers in the config and in the data"
# Not from /src: a build may write beside the sources, and that is read-only.
git -c safe.directory='*' clone -q file:///src /tmp/checkout
git -C /tmp/checkout -c advice.detachedHead=false checkout -q "$P"
sh /tmp/checkout/deploy/alpine/install.sh >/tmp/install.log 2>&1 || {
    cat /tmp/install.log
    fail "install.sh failed"
}
TOKEN=$(tr -dc 'A-Za-z0-9' </dev/urandom | head -c 40)
(umask 077 && printf '%s\n' "$TOKEN" >$ETC/laptop.token)
chown vigil:vigil $ETC/laptop.token
# Written over the example, whose owner and mode (root:vigil, 0640) stay.
cat >$ETC/config.toml <<CONFIG
# rehearsal marker
mode = "hub"

[[machines]]
name = "laptop"

[server]
allowed_hosts = ["hub.example.com"]

[[server.tokens]]
file = "$ETC/laptop.token"
scope = "push"
machine = "laptop"
CONFIG
su -s /bin/sh vigil -c "echo marker >$DATA/marker"
rc-service vigil start >/dev/null
wait_commit "$P" || fail "the plain install reports '$(health_commit)', expected P"
# Under the public name, as a machine pushes it.
curl -s -f -m 5 -X PUT -H 'Host: hub.example.com' -H "Authorization: Bearer $TOKEN" \
    -H 'Content-Type: application/json' --data-binary @- \
    "$HUB/ingest/laptop/sessions" >/dev/null <<'JSON' || fail "the hub refused the pushed session"
{"format": 1, "machine": "laptop", "generated_at": "2026-01-01T00:00:00Z", "vigil_version": "0",
 "sessions": [{"id": "rehearsal-1", "chain_id": "rehearsal-1", "title": "rehearsal session"}]}
JSON
kept >/tmp/kept.before
grep -q "^$DATA/hub/laptop.json vigil:vigil 600$" /tmp/kept.before || {
    cat /tmp/kept.before
    fail "the pushed session is not where it was expected"
}
expect "$P" $DEST "the plain install"
ok "install.sh's hub runs from $DEST/venv and holds a pushed session"

step "1. adopt at A, over the running plain install"
cat >/etc/ha-deploy/projects.conf <<REG
$ID name="vigil" mode=release repo=SDNick484/vigil src=$CHECKOUT dest=$DEST service=vigil user=vigil health=$HUB/healthz checks="gate,release"
REG
/opt/ha-deploy/bin/ha-deploy-root sync-doas
as_deploy "ha-deploy manifest-check $CHECKOUT/deploy/app.toml --project $ID" ||
    fail "deploy/app.toml is outside the registry pins"
as_deploy "ha-deploy adopt $ID --sha $A" || fail "adopt failed"
expect "$A" "$DEST/releases/$A" "after adopt"
[ "$(state result)" = adopted ] || fail "the state file's result is $(state result)"
[ "$(cat $DEST/current/COMMIT)" = "$(printf '%s\nSDNick484/vigil' "$A")" ] ||
    fail "COMMIT in the release is: $(cat $DEST/current/COMMIT)"
# Bytecode tied to the source's content (flags 3, the second word), so it is still good here.
for pyc in "$DEST/releases/$A"/venv/lib/python3.*/site-packages/vigil/__pycache__/cli.*.pyc; do
    [ "$(od -An -t u1 -j 4 -N 1 "$pyc" | tr -d ' ')" = 3 ] || fail "$pyc would be compiled at every start"
done
ok "adopted: the hub runs release A ($(du -sm "$DEST/releases/$A" | cut -f 1) MiB)"

step "2. deploy B"
git_deploy "-C $WORK push -q $ORIGIN $B:refs/heads/main"
as_deploy "ha-deploy run $ID deploy" >/dev/null || fail "the deploy of B failed"
expect "$B" "$DEST/releases/$B" "after the deploy of B"
[ "$(state result) $(state running) $(state previous)" = "deployed $B $A" ] ||
    fail "the state file after B: $(cat "$STATE")"
loose=$(find $DEST/releases ! -type l \( ! -user root -o -perm -0020 -o -perm -0002 \) | head -n 5)
[ -z "$loose" ] || fail "not root's, or writable by others, in a release: $loose"
ok "deployed B: the hub runs release B"

step "3. deploy C, which cannot start: the deployer must put B back"
git_deploy "-C $WORK push -q $ORIGIN $C:refs/heads/main"
if as_deploy "ha-deploy run $ID deploy" >/dev/null; then fail "the deploy of C reported success"; fi
grep -q 'rehearsal: release C cannot start' /var/log/vigil.log || fail "C was never started"
expect "$B" "$DEST/releases/$B" "after the rollback of C"
[ "$(state result) $(state running) $(state failed_sha)" = "rolled_back $B $C" ] ||
    fail "the state file after C: $(cat "$STATE")"
ok "C was rolled back: the hub runs release B"

step "4. install.sh refuses here, and the release needs nothing install.sh left in $DEST"
git -C /tmp/checkout -c advice.detachedHead=false checkout -q "$A"
if sh /tmp/checkout/deploy/alpine/install.sh >/tmp/install.log 2>&1; then
    fail "install.sh installed a copy that nothing runs"
fi
grep -q 'ha-deploy deploys this hub' /tmp/install.log || fail "install.sh said: $(cat /tmp/install.log)"
mkdir /tmp/plain
mv $DEST/venv $DEST/python $DEST/COMMIT /tmp/plain/
rc-service vigil restart >/dev/null
expect "$B" "$DEST/releases/$B" "without the plain install"
mv /tmp/plain/* $DEST/
ok "install.sh changed nothing, and the hub needs only $DEST/current"

step "5. back to the plain install, and to ha-deploy again"
as_deploy "ha-deploy hold $ID --reason rehearsal" >/dev/null || fail "hold failed"
rm $DEST/current
rc-service vigil restart >/dev/null
expect "$P" $DEST "back on the plain install"
sh /tmp/checkout/deploy/alpine/install.sh >/tmp/install.log 2>&1 || {
    cat /tmp/install.log
    fail "install.sh failed after $DEST/current was removed"
}
expect "$A" $DEST "after install.sh upgraded the plain install"
as_deploy "ha-deploy reset $ID --yes" >/dev/null || fail "reset failed"
# No --sha: it takes the commit the plain install reports.
as_deploy "ha-deploy adopt $ID" >/dev/null || fail "the second adopt failed"
as_deploy "ha-deploy release $ID" >/dev/null || fail "release failed"
expect "$A" "$DEST/releases/$A" "adopted again"
ok "the way back works, and so does the way forward"

step "6. rebuild the running release"
as_deploy "ha-deploy reset $ID --yes" >/dev/null || fail "reset failed"
rc-service vigil stop >/dev/null
rm -r "$DEST/releases/$A"
# Until it is back, a start must fail, not bring the old plain install back.
if rc-service vigil start >/dev/null 2>&1; then fail "the service started without its release"; fi
[ -z "$(hub_exe)" ] || fail "without its release, the hub runs as '$(hub_exe)'"
as_deploy "ha-deploy adopt $ID --sha $A" >/dev/null || fail "adopting the rebuilt release failed"
expect "$A" "$DEST/releases/$A" "after the rebuild"
ok "rebuilt: the hub runs release A"

rc-service vigil stop >/dev/null
printf '\nALL OK\n'
