set -eu
# Arguments: LAN_NAME... (XCP-ng network lan-NAME, created by xcp_networks)
# Removes router interfaces of dropped LANs, creates missing ones without
# plugging them, then prints "LAN NAME MAC VIF" for each desired LAN.
vm=$(xe vm-list name-label=router-v2 is-a-template=false is-control-domain=false --minimal)
case "$vm" in ''|*,*) echo 'Expected one router-v2 VM' >&2; exit 1;; esac
test "$(xe vm-param-get uuid="$vm" param-name=other-config param-key=xcpng-autoconfig-router)" = v2
uplink_vif=$(xe vif-list vm-uuid="$vm" device=0 --minimal)
case "$uplink_vif" in ''|*,*) echo 'Expected one router uplink interface' >&2; exit 1;; esac
desired=" $* "
stale=''

for vif in $(xe vif-list vm-uuid="$vm" --minimal | tr ',' ' '); do
    [ "$vif" != "$uplink_vif" ] || continue
    net=$(xe vif-param-get uuid="$vif" param-name=network-uuid)
    label=$(xe network-param-get uuid="$net" param-name=name-label)
    tag=$(xe network-param-get uuid="$net" param-name=other-config param-key=xcpng-autoconfig 2>/dev/null || true)
    if [ "$tag" != lan ]; then
        echo "The router has an interface on $label, which this project does not manage" >&2
        exit 1
    fi
    case "$desired" in *" ${label#lan-} "*) continue;; esac
    stale="$stale $vif"
done
# Without a guest agent, XAPI may refuse hot-unplug: the router is then
# stopped cleanly, its stale interfaces destroyed, and started again.
restart=false
for vif in $stale; do
    if [ "$(xe vif-param-get uuid="$vif" param-name=currently-attached)" = true ]; then
        if xe vif-param-get uuid="$vif" param-name=allowed-operations | grep -qw unplug; then
            xe vif-unplug uuid="$vif"
        else
            restart=true
        fi
    fi
done
if [ "$restart" = true ]; then
    xe vm-shutdown uuid="$vm"
fi
for vif in $stale; do
    xe vif-destroy uuid="$vif"
    echo CHANGED
done
if [ "$restart" = true ]; then
    xe vm-start uuid="$vm"
    echo REBOOTED
fi

for name in "$@"; do
    net=$(xe network-list name-label="lan-$name" --minimal)
    case "$net" in ''|*,*) echo "Expected one lan-$name network" >&2; exit 1;; esac
    vif=$(xe vif-list vm-uuid="$vm" network-uuid="$net" --minimal)
    case "$vif" in *,*) echo "Several router interfaces on lan-$name" >&2; exit 1;; esac
    if [ -z "$vif" ]; then
        device=$(xe vm-param-get uuid="$vm" param-name=allowed-VIF-devices | tr -d ' ' | tr ';' '\n' | grep -v '^0$' | head -n 1)
        if [ -z "$device" ]; then
            echo "No free interface slot left on the router for lan-$name" >&2
            exit 1
        fi
        vif=$(xe vif-create vm-uuid="$vm" network-uuid="$net" device="$device" mac=random)
        echo CHANGED
    fi
    printf 'LAN %s %s %s\n' "$name" "$(xe vif-param-get uuid="$vif" param-name=MAC)" "$vif"
done
