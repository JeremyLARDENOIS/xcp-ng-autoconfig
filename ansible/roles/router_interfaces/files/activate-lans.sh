#!/bin/sh
# Arguments: RECONFIGURE NAME=MAC=ADDRESS... for each declared LAN.
# Gives each LAN interface its stable name (the .link file only applies when
# udev sees a new device), reloads systemd-networkd and waits for addresses.
# RECONFIGURE=1 reapplies every LAN, after its systemd-networkd files changed.
set -eu
RECONFIGURE=$1
shift
for entry in "$@"; do
    name=${entry%%=*}
    rest=${entry#*=}
    mac=${rest%%=*}
    want=lan-$name
    current=''
    attempt=0
    while [ -z "$current" ]; do
        for dev in /sys/class/net/*; do
            if [ "$(cat "$dev/address")" = "$mac" ]; then
                current=${dev##*/}
            fi
        done
        if [ -z "$current" ]; then
            attempt=$((attempt+1))
            if [ "$attempt" -ge 30 ]; then
                echo "No interface with MAC $mac appeared for $want" >&2
                exit 1
            fi
            sleep 1
        fi
    done
    if [ "$current" != "$want" ]; then
        ip link set dev "$current" down
        ip link set dev "$current" name "$want"
        echo CHANGED
    fi
done
networkctl reload
for entry in "$@"; do
    name=${entry%%=*}
    address=${entry##*=}
    want=lan-$name
    if [ "$RECONFIGURE" = 1 ] || ! ip -4 -o address show dev "$want" | grep -qF " $address "; then
        networkctl reconfigure "$want"
        echo CHANGED
    fi
    attempt=0
    until ip -4 -o address show dev "$want" | grep -qF " $address "; do
        attempt=$((attempt+1))
        if [ "$attempt" -ge 20 ]; then
            echo "$want did not receive $address" >&2
            exit 1
        fi
        sleep 1
    done
done
