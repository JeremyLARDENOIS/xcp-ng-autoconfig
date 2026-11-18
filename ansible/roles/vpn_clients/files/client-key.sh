#!/bin/sh
# Generate a missing client private key and keep its public key in sync.
# The private key never leaves this file system or appears in Ansible output.
set -eu
umask 077
dir=$1
name=$2
key=$dir/$name.key
pub=$dir/$name.pub
valid() { printf '%s' "$1" | grep -Eqx '[A-Za-z0-9+/]{43}='; }
if [ ! -s "$key" ]; then
    generated=$(wg genkey)
    valid "$generated" || { echo 'wg genkey returned an invalid key' >&2; exit 1; }
    candidate=$(mktemp "$dir/.key.XXXXXX")
    trap 'rm -f "$candidate"' EXIT
    printf '%s\n' "$generated" > "$candidate"
    mv "$candidate" "$key"
    echo CHANGED
fi
chmod 0600 "$key"
derived=$(tr -d '\n' < "$key" | wg pubkey)
valid "$derived" || { echo "Invalid private key in $key" >&2; exit 1; }
if [ "$(cat "$pub" 2>/dev/null || true)" != "$derived" ]; then
    printf '%s\n' "$derived" > "$pub"
    echo CHANGED
fi
chmod 0600 "$pub"
