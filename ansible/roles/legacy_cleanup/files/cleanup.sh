set -eu
# Arguments: REMOVE_XOA (true|false) [TARGET_NETWORK]
# Removes everything the single-network layout installed on Dom0: router-v1,
# optionally xoa-v1, the private-net network, its services, firewall chains,
# routes and state files. The Debian template is kept: the new layout reuses it.
remove_xoa=$1
target_label=${2:-}
PATH=/opt/xensource/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin

destroy_vm() {
    label=$1; key=$2; value=$3
    for vm in $(xe vm-list name-label="$label" is-a-template=false is-control-domain=false --minimal | tr ',' ' '); do
        if [ "$(xe vm-param-get uuid="$vm" param-name=other-config param-key="$key" 2>/dev/null || true)" != "$value" ]; then
            echo "$label ($vm) was not created by this project; left in place" >&2
            exit 1
        fi
        seed=$(xe vm-param-get uuid="$vm" param-name=other-config param-key=seed-vdi 2>/dev/null || true)
        if [ "$(xe vm-param-get uuid="$vm" param-name=power-state)" != halted ]; then
            xe vm-shutdown uuid="$vm" force=true
        fi
        xe vm-uninstall uuid="$vm" force=true >/dev/null
        if [ -n "$seed" ] && xe vdi-list uuid="$seed" --minimal | grep -q .; then
            xe vdi-destroy uuid="$seed"
        fi
        echo "CHANGED removed VM $label"
    done
}
destroy_vm router-v1 xcpng-autoconfig-router v1
for template in $(xe template-list name-label=router-v1-failed-copy --minimal | tr ',' ' '); do
    xe template-uninstall template-uuid="$template" force=true >/dev/null
    echo 'CHANGED removed template router-v1-failed-copy'
done
if [ "$remove_xoa" = true ]; then
    destroy_vm xoa-v1 xcpng-autoconfig-xoa v1
fi

for service in xcpng-admin-vpn xcpng-sites-vpn xcpng-private-net; do
    if [ -e "/etc/systemd/system/$service.service" ]; then
        systemctl disable "$service.service" >/dev/null 2>&1 || true
        rm -f "/etc/systemd/system/$service.service"
        echo "CHANGED removed service $service"
    fi
    rm -f "/usr/local/sbin/$service"
done
systemctl daemon-reload

delete_jump() {
    table=$1; shift
    while iptables -t "$table" -C "$@" 2>/dev/null; do
        iptables -t "$table" -D "$@"
        echo "CHANGED removed jump $*"
    done
}
delete_jump filter INPUT -i private-net -j XCPNG-ADMIN-IN
delete_jump filter FORWARD -j XCPNG-ADMIN-FWD
delete_jump nat PREROUTING -j XCPNG-ADMIN-DNAT
delete_jump filter INPUT -i private-net -j XCPNG-SITES-IN
delete_jump filter FORWARD -j XCPNG-SITES-FWD
delete_jump filter OUTPUT -j XCPNG-SITES-OUT
delete_jump nat PREROUTING -j XCPNG-SITES-DNAT
delete_jump filter FORWARD -i private-net -j XCPNG-PRIVATE-FWD
delete_jump filter FORWARD -o private-net -j XCPNG-PRIVATE-FWD
delete_jump filter FORWARD -j XCPNG-HTTPS-FWD
delete_jump nat PREROUTING -j XCPNG-HTTPS-DNAT
delete_jump nat POSTROUTING -j XCPNG-HTTPS-SNAT

# Commented single rules, located by their comment.
delete_commented() {
    tool=$1; table=$2; chain=$3
    "$tool" -t "$table" -S "$chain" | grep -- '--comment xcpng-private-net' | sed 's/^-A /-D /' |
    while IFS= read -r rule; do
        # shellcheck disable=SC2086
        set -- $rule
        "$tool" -t "$table" "$@"
        echo "CHANGED removed $tool rule in $chain"
    done
}
delete_commented iptables nat POSTROUTING
delete_commented ip6tables filter FORWARD

for entry in filter:XCPNG-ADMIN-IN filter:XCPNG-ADMIN-FWD nat:XCPNG-ADMIN-DNAT \
             filter:XCPNG-SITES-IN filter:XCPNG-SITES-FWD filter:XCPNG-SITES-OUT nat:XCPNG-SITES-DNAT \
             filter:XCPNG-PRIVATE-FWD filter:XCPNG-HTTPS-FWD nat:XCPNG-HTTPS-DNAT nat:XCPNG-HTTPS-SNAT; do
    table=${entry%%:*}
    chain=${entry#*:}
    if iptables -t "$table" -S "$chain" >/dev/null 2>&1; then
        iptables -t "$table" -F "$chain"
        iptables -t "$table" -X "$chain"
        echo "CHANGED removed chain $chain"
    fi
done
rm -f /var/lib/xcpng-autoconfig/admin-vpn-route /var/lib/xcpng-autoconfig/sites-vpn-routes

network=$(xe network-list name-label=private-net --minimal)
case "$network" in *,*) echo 'Several private-net networks; remove them manually' >&2; exit 1;; esac
if [ -n "$network" ]; then
    # Dom0 leaves the LAN in any case: its connected route would conflict with
    # the route through the new router.
    if ip link show dev private-net >/dev/null 2>&1 && [ -n "$(ip -4 -o address show dev private-net)" ]; then
        ip -4 address flush dev private-net
        ip -4 route flush dev private-net
        echo 'CHANGED removed the Dom0 address on private-net'
    fi
    # With a target LAN, every VM (not snapshot or template) still attached is
    # moved to it, live when XAPI allows it, keeping its addresses.
    if [ -n "$target_label" ]; then
        target=$(xe network-list name-label="$target_label" other-config:xcpng-autoconfig=lan --minimal)
        case "$target" in ''|*,*) echo "Expected one project network $target_label; run site.yml first" >&2; exit 1;; esac
        for vif in $(xe vif-list network-uuid="$network" --minimal | tr ',' ' '); do
            vm=$(xe vif-param-get uuid="$vif" param-name=vm-uuid)
            name=$(xe vm-param-get uuid="$vm" param-name=name-label)
            if [ "$(xe vm-param-get uuid="$vm" param-name=is-a-snapshot)" = true ] ||
               [ "$(xe vm-param-get uuid="$vm" param-name=is-a-template)" = true ]; then
                continue
            fi
            if xe vif-move uuid="$vif" network-uuid="$target" >/dev/null 2>&1; then
                echo "CHANGED moved $name to $target_label"
            else
                echo "KEPT $name: XAPI refused to move it; shut it down and rerun"
            fi
        done
    fi
    # Snapshots and templates keep referencing the network: it then stays, unused.
    remaining=''
    blocking=''
    for vif in $(xe vif-list network-uuid="$network" --minimal | tr ',' ' '); do
        vm=$(xe vif-param-get uuid="$vif" param-name=vm-uuid)
        name=$(xe vm-param-get uuid="$vm" param-name=name-label)
        remaining="$remaining${remaining:+, }$name"
        if [ "$(xe vm-param-get uuid="$vm" param-name=is-a-snapshot)" != true ] &&
           [ "$(xe vm-param-get uuid="$vm" param-name=is-a-template)" != true ]; then
            blocking="$blocking${blocking:+, }$name"
        fi
    done
    if [ -n "$blocking" ]; then
        echo "KEPT private-net: still used by $blocking. After site.yml, rerun with -e legacy_cleanup_lan=LAN to move them"
        exit 0
    fi
    if [ -n "$remaining" ]; then
        echo "KEPT private-net: only referenced by snapshots or templates ($remaining); delete them to remove the network"
        exit 0
    fi
    xe network-destroy uuid="$network"
    echo 'CHANGED removed network private-net'
fi
