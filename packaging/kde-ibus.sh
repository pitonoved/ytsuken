#!/bin/bash
set -euo pipefail
ulimit -c 0

if [[ -z ${WAYLAND_SOCKET:-} || -z ${XDG_RUNTIME_DIR:-} ]]; then
    echo 'Запустите этот метод ввода через настройки виртуальной клавиатуры KDE.' >&2
    exit 1
fi

runtime=$(dirname -- "$0")/runtime
session_dir=$XDG_RUNTIME_DIR/smeni-layout
mkdir -m 700 -p -- "$session_dir"
exec 9>"$session_dir/ibus.lock"
flock -n 9 || exit 1
export IBUS_ADDRESS="unix:path=$session_dir/ibus.sock"
export IBUS_COMPONENT_PATH="$runtime/components"
export XDG_CONFIG_HOME="$session_dir/config" XDG_CACHE_HOME="$session_dir/cache"
export GSETTINGS_BACKEND=memory
rm -f -- "$session_dir/ibus.sock"

daemon= frontend=
cleanup() {
    for pid in "$frontend" "$daemon"; do
        if [[ -n $pid ]]; then kill "$pid" 2>/dev/null || true; fi
    done
    wait || true
    rm -f -- "$session_dir/ibus.sock"
}
trap cleanup EXIT
trap 'exit 143' TERM
trap 'exit 130' INT

wayland_fd=$WAYLAND_SOCKET
(
    exec {wayland_fd}<&-
    unset WAYLAND_SOCKET
    exec "$runtime/ibus-daemon" --address "$IBUS_ADDRESS" --cache none \
        --panel disable --config disable --emoji-extension disable
) &
daemon=$!

for _ in {1..100}; do
    [[ -S $session_dir/ibus.sock ]] && break
    kill -0 "$daemon"
    sleep 0.05
done
[[ -S $session_dir/ibus.sock ]]
"$runtime/ibus-wayland" &
frontend=$!
exec {wayland_fd}<&-
wait -n "$frontend" "$daemon"
