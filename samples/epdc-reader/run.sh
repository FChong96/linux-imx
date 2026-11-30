#!/bin/sh
# SPDX-License-Identifier: MIT
set -eu
cd "$(dirname "$0")"
svc=$(systemctl is-active weston.service || :)
sock=$(systemctl is-active weston.socket || :)
restore() {
    if [ "$sock" = active ]; then systemctl start weston.socket; fi
    if [ "$svc" = active ]; then systemctl start weston.service; fi
}
trap restore EXIT
trap 'exit 130' INT
trap 'exit 143' TERM HUP
systemctl stop weston.socket weston.service
entry=reader.py
if [ "${1:-}" = --pdf ]; then
    shift
    entry=pdfreader.py
fi
QT_QPA_PLATFORM=offscreen python3 "$entry" "$@"
