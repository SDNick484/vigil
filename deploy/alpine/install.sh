#!/bin/sh
# install.sh: install a vigil hub on Alpine Linux (OpenRC), and upgrade it when run again.
#
#   doas sh deploy/alpine/install.sh            (from a checkout of this repository)
#   doas sh deploy/alpine/install.sh --from 'vigil-sessions @ git+https://github.com/SDNick484/vigil'
#
# Run it as root. Alpine before 3.24 has an older Python than the 3.14 vigil needs, so it installs
# uv, lets uv fetch a standalone CPython 3.14 for musl into /opt/vigil/python, and builds a venv in
# /opt/vigil/venv. Config goes in /etc/vigil, data in /var/lib/vigil, both kept when it runs again.
# Where ha-deploy deploys the hub (/opt/vigil/current exists), it refuses and changes nothing.
# Run `sh install.sh --help` for the options.

set -eu

PREFIX_DIR=/opt/vigil
SERVICE_USER=vigil
SERVICE_GROUP=vigil
PYTHON_VERSION=3.14
PACKAGE=vigil-sessions

usage() {
    emit <<'EOF2'
Usage: sh install.sh [options]

Installs vigil as an OpenRC service run by the system user "vigil". Running it again upgrades
the code, keeps /etc/vigil/config.toml and everything in /var/lib/vigil, and restarts the
service if it is running.

Options:
  --from SPEC    what to install: a folder holding a vigil checkout, or a pip requirement
                 such as 'vigil-sessions @ git+https://github.com/SDNick484/vigil'
                 (default: the checkout this script sits in)
  --dry-run      print every action and change nothing
  -h, --help     show this text

Set ROOT to a folder to install under it instead of / (for a staging tree; the service
paths inside the files are not rewritten). It needs root, apk, and a network connection.
EOF2
}

say() { printf '%s\n' "$*"; }
# Copy standard input to standard output with shell built-ins only (no `cat`).
emit() {
    while IFS= read -r line; do
        printf '%s\n' "$line"
    done
}
warn() { printf 'install.sh: %s\n' "$*" >&2; }
die() {
    warn "$*"
    exit 1
}

# Print the command, then run it unless this is a dry run.
run() {
    if [ "$DRY_RUN" = 1 ]; then
        say "would run: $*"
    else
        say "+ $*"
        "$@"
    fi
}

parse_args() {
    FROM=""
    DRY_RUN=0
    while [ $# -gt 0 ]; do
        case "$1" in
            --from)
                [ $# -ge 2 ] || die "--from needs a value"
                FROM="$2"
                shift 2
                ;;
            --dry-run)
                DRY_RUN=1
                shift
                ;;
            -h | --help)
                usage
                exit 0
                ;;
            *) die "unknown option: $1 (see --help)" ;;
        esac
    done
}

# Where this script sits, and the two files it installs from there.
locate() {
    case "$0" in
        */*) here="${0%/*}" ;;
        *) here="." ;;
    esac
    HERE=$(cd "$here" && pwd) || die "cannot find the folder of $0"
    INITD_SRC="$HERE/vigil.initd"
    CONFIG_SRC="$HERE/config.example.toml"
    [ -f "$INITD_SRC" ] || die "missing $INITD_SRC"
    [ -f "$CONFIG_SRC" ] || die "missing $CONFIG_SRC"
    if [ -z "$FROM" ]; then
        FROM=$(cd "$HERE/../.." && pwd) || die "cannot find the checkout above $HERE"
    fi
}

check_root() {
    [ "$DRY_RUN" = 1 ] && return 0
    [ -z "$ROOT" ] || return 0
    [ "$(id -u)" = 0 ] || die "run this as root (it creates a system user and writes under /etc, /opt and /var/lib)"
}

# The init script runs /opt/vigil/current when there is one, so a copy installed beside it would
# never run. The same test as in vigil.initd: a link to a release that is gone counts too.
check_not_deployed() {
    current="$ROOT$PREFIX_DIR/current"
    if [ -e "$current" ] || [ -L "$current" ]; then
        die "$current exists: ha-deploy deploys this hub, and the service would not run what this script installs. Nothing was changed. Upgrade it with ha-deploy (ha-deploy run <project id> deploy); the README's \"Deploy a hub with ha-deploy\" says how to go back to this script."
    fi
}

create_user() {
    if [ "$DRY_RUN" = 1 ] || ! getent group "$SERVICE_GROUP" >/dev/null 2>&1; then
        run addgroup -S "$SERVICE_GROUP"
    fi
    if [ "$DRY_RUN" = 1 ] || ! id "$SERVICE_USER" >/dev/null 2>&1; then
        run adduser -S -D -H -G "$SERVICE_GROUP" "$SERVICE_USER"
    fi
}

install_python() {
    run apk add --no-cache uv
    run env UV_PYTHON_INSTALL_DIR="$ROOT$PREFIX_DIR/python" uv python install "$PYTHON_VERSION"
    run env UV_PYTHON_INSTALL_DIR="$ROOT$PREFIX_DIR/python" \
        uv venv --python "$PYTHON_VERSION" --allow-existing "$ROOT$PREFIX_DIR/venv"
}

install_vigil() {
    # A folder is installed as it is; anything else is a pip requirement. The package is
    # reinstalled so that running this again picks up new code even at the same version.
    if [ -d "$FROM" ]; then
        run uv pip install --python "$ROOT$PREFIX_DIR/venv/bin/python" \
            --reinstall-package "$PACKAGE" "$FROM"
    else
        run uv pip install --python "$ROOT$PREFIX_DIR/venv/bin/python" \
            --upgrade --reinstall-package "$PACKAGE" "$FROM"
    fi
}

# The commit checked out in the folder $FROM, on standard output; fails when $FROM is not the top
# of a git checkout, has modified tracked files, or git is not installed.
checkout_commit() (
    [ -d "$FROM" ] || exit 1
    command -v git >/dev/null 2>&1 || exit 1
    dir=$(cd "$FROM" && pwd -P) || exit 1
    unset GIT_DIR GIT_WORK_TREE GIT_INDEX_FILE
    # A checkout inside another repository must not be taken for that repository's.
    [ "$(git_read "$dir" rev-parse --show-toplevel)" = "$dir" ] || exit 1
    changes=$(git_read "$dir" status --porcelain --untracked-files=no) || exit 1
    [ -z "$changes" ] || exit 1
    commit=$(git_read "$dir" rev-parse --verify HEAD) || exit 1
    case "$commit" in
        *[!0-9a-f]*) exit 1 ;;
    esac
    [ "${#commit}" = 40 ] || exit 1
    say "$commit"
)

# git, reading the checkout $1. As root, git refuses a checkout another user owns unless
# safe.directory names it. Nothing is written there (no refreshed index left owned by root), and
# no fsmonitor program the checkout configures is run.
git_read() {
    checkout="$1"
    shift
    git --no-optional-locks -c safe.directory="$checkout" -c core.fsmonitor=false \
        -C "$checkout" "$@" 2>/dev/null
}

# Record the commit of a checkout beside the venv: the package installed from a folder does not
# say it (its direct_url.json names only the folder), and vigil reports it at /healthz. Whatever
# else was installed, an earlier stamp no longer describes it, so it goes.
stamp_commit() {
    stamp="$ROOT$PREFIX_DIR/COMMIT"
    commit=$(checkout_commit) || commit=""
    if [ -z "$commit" ]; then
        [ ! -d "$FROM" ] || say "no commit to record: $FROM is not a git checkout without changes (or git is missing)"
        if [ "$DRY_RUN" = 1 ] || [ -e "$stamp" ] || [ -L "$stamp" ]; then
            run rm -f "$stamp"
        fi
    elif [ "$DRY_RUN" = 1 ]; then
        say "would write: $stamp ($commit)"
    else
        say "+ write $stamp ($commit)"
        printf '%s\n' "$commit" >"$stamp.new"
        chmod 0644 "$stamp.new"
        mv -f "$stamp.new" "$stamp"
    fi
}

install_files() {
    run install -d -m 0755 "$ROOT/etc/init.d"
    run install -m 0755 "$INITD_SRC" "$ROOT/etc/init.d/vigil"
    run install -d -m 0750 -o root -g "$SERVICE_GROUP" "$ROOT/etc/vigil"
    run install -d -m 0700 -o "$SERVICE_USER" -g "$SERVICE_GROUP" "$ROOT/var/lib/vigil"
    if [ "$DRY_RUN" = 1 ] || [ ! -e "$ROOT/etc/vigil/config.toml" ]; then
        run install -m 0640 -o root -g "$SERVICE_GROUP" "$CONFIG_SRC" "$ROOT/etc/vigil/config.toml"
    else
        say "keeping the existing $ROOT/etc/vigil/config.toml"
    fi
}

# An upgrade of a hub that is running: restart it, or it keeps serving the old code (with the new
# templates, which can fail every page). A first install starts nothing, and neither does a
# staging tree (ROOT), whose service is not the one running here.
restart_if_running() {
    RESTARTED=0
    [ -z "$ROOT" ] || return 0
    if [ "$DRY_RUN" = 1 ]; then
        say "would run: rc-service vigil restart (if it is running)"
        return 0
    fi
    if rc-service vigil status >/dev/null 2>&1; then
        run rc-service vigil restart
        RESTARTED=1
    fi
}

upgraded() {
    emit <<EOF2

vigil is upgraded in $PREFIX_DIR and restarted, with the existing config and data.
Check it: curl -s 127.0.0.1:7787/api/v1/health
EOF2
}

next_steps() {
    emit <<EOF2

vigil is installed in $PREFIX_DIR. Next:

  1. Edit /etc/vigil/config.toml: your hub's public name, your machines, and your Cloudflare
     Access team domain and AUD tag. Every value in it is a placeholder.
  2. Make the read token the example names, readable by the service only:
         (umask 077; tr -dc 'A-Za-z0-9' < /dev/urandom | head -c 40 > /etc/vigil/read.token)
         chown $SERVICE_USER:$SERVICE_GROUP /etc/vigil/read.token
     (or delete the [[server.tokens]] table).
  3. Start it, and start it at boot:
         rc-update add vigil default
         rc-service vigil start
  4. Check it: curl -s 127.0.0.1:7787/api/v1/health
EOF2
}

main() {
    parse_args "$@"
    ROOT="${ROOT:-/}"
    ROOT="${ROOT%/}" # empty means the real root: "$ROOT/etc" is then /etc
    locate
    check_root
    check_not_deployed
    [ "$DRY_RUN" = 1 ] && say "dry run: nothing will be changed"
    say "installing $FROM"
    create_user
    install_python
    install_vigil
    stamp_commit
    install_files
    restart_if_running
    if [ "$RESTARTED" = 1 ]; then
        upgraded
    else
        next_steps
    fi
}

main "$@"
