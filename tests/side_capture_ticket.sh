#!/bin/bash
# Exercise the production checks in an ordinary scratch directory.
set -euo pipefail
umask 077
board=${1:?pass the path to the board script}
guard=$(mktemp -d)
trap 'rm -rf -- "$guard"' EXIT
source <(sed -n '/^matches_ticket() {/,/^restore() {/ { /^restore() {/!p; }' "$board")
ticket=first
issued=$SECONDS
printf '%s\n' "$ticket" >"$guard/armed"
rejected() {
    if acknowledged; then echo "unexpected acknowledgement: $1" >&2; exit 1; fi
}
rejected missing
touch "$guard/ready"
rejected empty
echo previous >"$guard/ready"
rejected stale
echo foreign >"$guard/ready"
rejected foreign
printf 'first\nextra\n' >"$guard/ready"
rejected multiline
echo first >"$guard/ready"
acknowledged
issued=$((SECONDS-34))
rejected expired
issued=$SECONDS
echo foreign >"$guard/armed"
rejected wrong_owner
echo first >"$guard/armed"
reservation() { return 0; }
fail() { echo "$1" >&2; exit 3; }
# Cross the renewal boundary repeatedly, removing the old acknowledgement
# before publishing the new ticket. No live watchdog or PCM is used here.
for round in {1..25}; do
    (
        for ((i=0; i<1000; i++)); do
            if [[ $(cat "$guard/armed") != "$ticket" ]]; then break; fi
            sleep .005
        done
        [[ $(cat "$guard/armed") != "$ticket" ]]
        rm "$guard/ready"
        sleep .065
        cp "$guard/armed" "$guard/next"
        mv "$guard/next" "$guard/ready"
    ) &
    responder=$!
    renew
    wait "$responder"
    acknowledged
done
# A permanently missing new acknowledgement must take the guarded exit.
rc=0
(renew) 2>"$guard/timeout.log" || rc=$?
[[ $rc == 3 ]]
grep -qx guard-unacknowledged "$guard/timeout.log"
echo 'PASS 25 renewals, exact active acknowledgement, stale/absent/foreign/expired rejection and missing-ack timeout'
