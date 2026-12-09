#!/bin/bash
# Clean-install check for one distro. Used by .github/workflows/tests.yml;
# run it the same way in a fresh container:
#
#   ./packaging/ci/run.sh all arch|debian|fedora    (as root, from the clone)
#
# Steps: install system packages, make a non-root user, then as that user:
# build the native Waybar module and run its C tests, unit tests without a
# display, the full suite (GUI and native module too) under headless sway,
# `make install` / `make uninstall` (with a module load check), `pip install .`
# into a venv, and on Arch the PKGBUILD (printsrcinfo + makepkg -si).
#
# The package lists below are the ones packaging/DEPENDENCIES.md documents;
# tests/test_packaging.py checks that both say the same thing.
set -euo pipefail

# --- package lists (runtime = what users need; build = to compile the native
# --- Waybar module; test = what CI adds) ---------------------------------------
ARCH_RUNTIME="python python-requests python-gobject python-cairo gtk4 libadwaita gtk4-layer-shell gtk3"
ARCH_BUILD="gcc meson pkgconf gtk3"
ARCH_TEST="sway wtype dbus make git lua sudo base-devel python-pip python-setuptools python-build python-installer python-wheel"
DEBIAN_RUNTIME="python3 python3-requests python3-gi python3-gi-cairo gir1.2-gtk-4.0 gir1.2-adw-1 libgtk4-layer-shell0 gir1.2-gtk4layershell-1.0 libgtk-3-0t64"
DEBIAN_BUILD="gcc libc6-dev meson libgtk-3-dev pkg-config"
DEBIAN_TEST="sway wtype dbus make git lua5.4 python3-venv python3-pip python3-setuptools ca-certificates util-linux procps"
FEDORA_RUNTIME="python3 python3-requests python3-gobject python3-cairo gobject-introspection gtk4 libadwaita gtk4-layer-shell gtk3"
FEDORA_BUILD="gcc meson gtk3-devel pkgconf-pkg-config"
FEDORA_TEST="sway wtype dbus-daemon make git lua python3-pip python3-setuptools util-linux shadow-utils findutils procps-ng"

USER_NAME=builder
SRC_HOME=/home/$USER_NAME/src

# Turn ResourceWarnings (unclosed files, sockets, HTTP responses) into errors.
# A warning raised in a destructor is only printed ("Exception ignored ..."),
# so check_no_leaks also fails the job if a test log mentions one.
PYW="-W error::ResourceWarning"

log() { printf '\n=== %s ===\n' "$*"; }

check_no_leaks() {
    # "ResourceWarning:" is the warning itself (dbus-daemon logs echo the
    # command line, which names the -W option without a colon).
    if grep -n "ResourceWarning:" "$1"; then
        echo "a test leaked a resource (see ResourceWarning above)"; exit 1
    fi
}

deps() {
    case $1 in
    arch)
        pacman -Syu --noconfirm --needed $ARCH_RUNTIME $ARCH_BUILD $ARCH_TEST ;;
    debian)
        export DEBIAN_FRONTEND=noninteractive
        apt-get update
        apt-get install -y --no-install-recommends $DEBIAN_RUNTIME $DEBIAN_BUILD $DEBIAN_TEST ;;
    fedora)
        dnf install -y --setopt=install_weak_deps=False $FEDORA_RUNTIME $FEDORA_BUILD $FEDORA_TEST ;;
    *) echo "unknown distro: $1" >&2; exit 2 ;;
    esac
}

make_user() {
    id "$USER_NAME" >/dev/null 2>&1 || useradd -m "$USER_NAME"
    if [ "$1" = arch ]; then
        echo "$USER_NAME ALL=(ALL) NOPASSWD: ALL" > /etc/sudoers.d/$USER_NAME
        chmod 440 /etc/sudoers.d/$USER_NAME
    fi
    rm -rf "$SRC_HOME"
    cp -a . "$SRC_HOME"
    chown -R "$USER_NAME:" "$SRC_HOME"
}

# ---- user steps --------------------------------------------------------------

start_sway() {
    export XDG_RUNTIME_DIR=/tmp/xdg-rt-$USER_NAME
    mkdir -p "$XDG_RUNTIME_DIR"; chmod 700 "$XDG_RUNTIME_DIR"
    rm -f "$XDG_RUNTIME_DIR"/wayland-1*
    WLR_BACKENDS=headless WLR_LIBINPUT_NO_DEVICES=1 WLR_RENDERER=pixman \
        sway -c /dev/null >/tmp/sway-$USER_NAME.log 2>&1 &
    SWAY_PID=$!
    trap 'kill $SWAY_PID 2>/dev/null || true' EXIT
    for _ in $(seq 50); do
        [ -S "$XDG_RUNTIME_DIR/wayland-1" ] && break
        sleep 0.2
    done
    if [ ! -S "$XDG_RUNTIME_DIR/wayland-1" ]; then
        echo "sway did not start:"; cat /tmp/sway-$USER_NAME.log; exit 1
    fi
    export WAYLAND_DISPLAY=wayland-1 GDK_BACKEND=wayland
}

user_tests() {
    cd "$SRC_HOME"
    python3 --version

    log "native Waybar module: build and C tests (gesture recognizer replays the touchpad trace)"
    meson setup build/native native
    meson compile -C build/native
    meson test -C build/native --print-errorlogs

    log "non-GUI tests (no display)"
    rc=0
    env -u WAYLAND_DISPLAY -u DISPLAY python3 $PYW -m unittest discover -s tests 2>&1 \
        | tee /tmp/nogui.log || rc=$?
    if [ "$rc" -ne 0 ]; then
        echo "non-GUI tests failed (exit $rc)"; exit "$rc"
    fi
    check_no_leaks /tmp/nogui.log

    log "full suite under headless sway"
    start_sway
    python3 packaging/ci/gui_check.py
    # No retries: every test must pass on the first run.
    rc=0
    VINYL_BAR_NATIVE_REQUIRED=1 dbus-run-session -- python3 $PYW -m unittest discover -s tests -v 2>&1 \
        | tee /tmp/suite.log || rc=$?
    if [ "$rc" -ne 0 ]; then
        echo "test suite failed (exit $rc)"; exit "$rc"
    fi
    check_no_leaks /tmp/suite.log
    echo "Skipped tests:"; grep -E '\.\.\. skipped' /tmp/suite.log || echo "  (none)"
    # The skip note is on the same line as the test name; "ok" may not be
    # (warnings can come between), so count names and skips only.
    for group in test_panel_gui test_native_module; do
        total=$(grep -cE "\\(${group}\\.[^)]*\\) \\.\\.\\. " /tmp/suite.log || true)
        skipped=$(grep -cE "\\(${group}\\..*\\.\\.\\. skipped" /tmp/suite.log || true)
        echo "$group: $total run, $skipped skipped"
        if [ "$total" -eq 0 ] || [ "$skipped" -ne 0 ]; then
            echo "$group did not run under sway"; exit 1
        fi
    done

    log "make install PREFIX=\$HOME/.local"
    make install PREFIX="$HOME/.local"
    (cd /tmp && "$HOME/.local/bin/vinyl-bar" --version)
    (cd /tmp && VINYL_BAR_FAKE=1 timeout 3 "$HOME/.local/bin/vinyl-bar" status | head -n 1) || true
    smoke_panel "$HOME/.local/bin/vinyl-bar"
    smoke_module "$HOME/.local/lib/vinyl-bar/vinyl_bar_waybar.so" "$HOME/.local/bin/vinyl-bar"
    make uninstall PREFIX="$HOME/.local"
    test ! -e "$HOME/.local/bin/vinyl-bar"
    test ! -e "$HOME/.local/share/vinyl-bar"
    test ! -e "$HOME/.local/lib/vinyl-bar"

    log "pip install . into a venv with --system-site-packages"
    python3 -m venv --system-site-packages /tmp/venv-$USER_NAME
    /tmp/venv-$USER_NAME/bin/pip install --quiet "$SRC_HOME"
    (cd /tmp && /tmp/venv-$USER_NAME/bin/vinyl-bar --version)
    test -f /tmp/venv-$USER_NAME/share/vinyl-bar/contrib/waybar/vinyl-bar.jsonc
    smoke_panel /tmp/venv-$USER_NAME/bin/vinyl-bar
}

# The installed panel must start and stay up (fake backend) until killed.
smoke_panel() {
    local rc=0
    (cd /tmp && VINYL_BAR_FAKE=1 dbus-run-session -- timeout 6 "$1" panel) \
        >/tmp/panel.log 2>&1 || rc=$?
    cat /tmp/panel.log
    if [ "$rc" -ne 124 ]; then
        echo "panel exited early (code $rc)"; exit 1
    fi
    if grep -q Traceback /tmp/panel.log; then
        echo "panel printed a Python error"; exit 1
    fi
    echo "panel stayed up for 6 s: ok"
}

# The installed Waybar module must load in the Waybar-like test host, start
# the installed `vinyl-bar status` (fake backend) and show its state.
smoke_module() {
    local module=$1 command=$2 rc=0
    test -x "$module"
    printf 'wait-class playing 20000\nreport\ndeinit\nwait 500\n' > /tmp/smoke-module.txt
    (cd /tmp && VINYL_BAR_FAKE=1 "$SRC_HOME/build/native/vinyl-test-host" "$module" \
        /tmp/smoke-module.txt "command=\"$command\"") >/tmp/module.log 2>&1 || rc=$?
    cat /tmp/module.log
    if [ "$rc" -ne 0 ] || ! grep -q '"playing": true' /tmp/module.log; then
        echo "native module smoke test failed (exit $rc)"; exit 1
    fi
    echo "native module loaded and showed the helper's state: ok"
}

user_arch_pkg() {
    cd "$SRC_HOME"
    log "makepkg --printsrcinfo"
    (cd packaging/arch && makepkg --printsrcinfo) > /tmp/srcinfo
    diff -u packaging/arch/.SRCINFO /tmp/srcinfo

    log "makepkg -si from this checkout"
    rm -rf /tmp/pkgbuild && mkdir -p /tmp/pkgbuild
    sed "s|^source=.*|source=(\"\$_pkgname::git+file://$SRC_HOME#commit=$(git rev-parse HEAD)\")|" \
        packaging/arch/PKGBUILD > /tmp/pkgbuild/PKGBUILD
    grep '^source=' /tmp/pkgbuild/PKGBUILD
    (cd /tmp/pkgbuild && makepkg -si --noconfirm)
    pacman -Qi vinyl-bar-git
    pacman -Ql vinyl-bar-git | grep -E 'bin/vinyl-bar|style.css|contrib|vinyl_bar_waybar.so'
    (cd /tmp && /usr/bin/vinyl-bar --version)
    start_sway
    smoke_panel /usr/bin/vinyl-bar
    smoke_module /usr/lib/vinyl-bar/vinyl_bar_waybar.so /usr/bin/vinyl-bar
    sudo pacman -Rns --noconfirm vinyl-bar-git
}

main() {
    # Use the distro Python (it has PyGObject), not a /usr/local one.
    export PATH=/usr/bin:/bin:/usr/sbin:/sbin:$PATH
    local step=$1 distro=${2:-}
    case $step in
    deps) deps "$distro" ;;
    user) make_user "$distro" ;;
    user-tests) user_tests ;;
    user-arch-pkg) user_arch_pkg ;;
    all)
        deps "$distro"
        make_user "$distro"
        runuser -u "$USER_NAME" -- "$SRC_HOME/packaging/ci/run.sh" user-tests
        if [ "$distro" = arch ]; then
            runuser -u "$USER_NAME" -- "$SRC_HOME/packaging/ci/run.sh" user-arch-pkg
        fi
        log "all steps passed on $distro" ;;
    *) echo "usage: $0 all|deps|user DISTRO | user-tests | user-arch-pkg" >&2; exit 2 ;;
    esac
}

main "$@"
