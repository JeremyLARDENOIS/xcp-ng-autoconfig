set -eu
# Arguments: SR TEMPLATE NETWORK_LABEL MEMORY_MIB VCPUS DISK_GIB INSTANCE ADDRESS/PREFIX
sr=$1
template=$2
label=$3
memory=$(($4 * 1048576))
vcpus=$5
disk_size=$(($6 * 1073741824))
instance=$7
cidr=$8
name="xo-$instance"
network=$(xe network-list name-label="$label" --minimal)
case "$network" in ''|*,*) echo "Expected one $label network" >&2; exit 1;; esac
vm=$(xe vm-list name-label="$name" is-a-template=false is-control-domain=false --minimal)
case "$vm" in *,*) echo "Multiple $name VMs" >&2; exit 1;; esac
if [ -z "$vm" ]; then
    vm=$(xe vm-install template-uuid="$template" sr-uuid="$sr" new-name-label="$name")
    xe vm-param-set uuid="$vm" other-config:xcpng-autoconfig-xoa-instance="$instance" other-config:xcpng-autoconfig-xoa-kind=sources other-config:xcpng-autoconfig-address="$cidr"
    xe vm-memory-limits-set uuid="$vm" static-min="$memory" static-max="$memory" dynamic-min="$memory" dynamic-max="$memory"
    xe vm-param-set uuid="$vm" VCPUs-max="$vcpus"
    xe vm-param-set uuid="$vm" VCPUs-at-startup="$vcpus"
    echo CHANGED
fi
test "$(xe vm-param-get uuid="$vm" param-name=other-config param-key=xcpng-autoconfig-xoa-instance)" = "$instance"
test "$(xe vm-param-get uuid="$vm" param-name=other-config param-key=xcpng-autoconfig-xoa-kind)" = sources
test "$(xe vm-param-get uuid="$vm" param-name=is-a-template)" = false
root_vbd=$(xe vbd-list vm-uuid="$vm" userdevice=0 --minimal)
case "$root_vbd" in ''|*,*) echo 'Expected one root disk' >&2; exit 1;; esac
root=$(xe vbd-param-get uuid="$root_vbd" param-name=vdi-uuid)
test "$(xe vdi-param-get uuid="$root" param-name=sr-uuid)" = "$sr"
if [ "$(xe vdi-param-get uuid="$root" param-name=virtual-size)" -lt "$disk_size" ]; then
    test "$(xe vm-param-get uuid="$vm" param-name=power-state)" = halted
    xe vdi-resize uuid="$root" disk-size="$disk_size"
    echo CHANGED
fi
vif=$(xe vif-list vm-uuid="$vm" device=0 --minimal)
case "$vif" in *,*) echo 'Expected one interface' >&2; exit 1;; esac
if [ -z "$vif" ]; then
    test "$(xe vm-param-get uuid="$vm" param-name=power-state)" = halted
    vif=$(xe vif-create vm-uuid="$vm" network-uuid="$network" device=0 mac=random)
    echo CHANGED
fi
# The address comes from the first-boot seed: it cannot change afterwards.
if [ "$(xe vif-param-get uuid="$vif" param-name=network-uuid)" != "$network" ] ||
   [ "$(xe vm-param-get uuid="$vm" param-name=other-config param-key=xcpng-autoconfig-address)" != "$cidr" ]; then
    echo "$name was deployed on another network or address; remove it to redeploy" >&2
    exit 1
fi
printf 'VM_UUID=%s\n' "$vm"
printf 'VIF_MAC=%s\n' "$(xe vif-param-get uuid="$vif" param-name=MAC)"
