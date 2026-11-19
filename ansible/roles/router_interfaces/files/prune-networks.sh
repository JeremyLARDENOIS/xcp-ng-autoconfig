set -eu
# Arguments: LAN_NAME... still declared in the inventory.
# Destroys project LAN networks that were removed from the inventory, once no
# VM uses them anymore. VMs still attached must be moved first.
desired=" $* "
for net in $(xe network-list other-config:xcpng-autoconfig=lan --minimal | tr ',' ' '); do
    label=$(xe network-param-get uuid="$net" param-name=name-label)
    case "$desired" in *" ${label#lan-} "*) continue;; esac
    vifs=$(xe vif-list network-uuid="$net" --minimal)
    if [ -n "$vifs" ]; then
        vms=$(xe vif-list network-uuid="$net" params=vm-name-label --minimal)
        echo "$label was removed from the inventory but is still used by: $vms" >&2
        exit 1
    fi
    xe network-destroy uuid="$net"
    echo CHANGED
done
