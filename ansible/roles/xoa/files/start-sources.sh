set -eu
# Arguments: VM SR STAGE REPO BRANCH NODE_MAJOR INSTANCE CONFIG_BASE64
vm=$1
sr=$2
stage=$3
repo=$4
branch=$5
node=$6
name="xo-$7"
config=$8
cd "$stage"
sha256sum --check seed.sha256
wanted=$(awk '{print $1}' seed.sha256)
imported=$(xe vm-param-get uuid="$vm" param-name=other-config param-key=seed-sha256 2>/dev/null || true)
if [ -n "$imported" ] && [ "$imported" != "$wanted" ]; then
    echo "Cloud-init seed changed (SSH key); remove $name to redeploy it" >&2
    exit 1
fi
vbd=$(xe vbd-list vm-uuid="$vm" userdevice=1 --minimal)
case "$vbd" in *,*) echo 'Multiple seed attachments' >&2; exit 1;; esac
if [ -z "$imported" ]; then
    test "$(xe vm-param-get uuid="$vm" param-name=power-state)" = halted
    disk=$(xe vm-param-get uuid="$vm" param-name=other-config param-key=seed-vdi 2>/dev/null || true)
    if [ -z "$disk" ]; then
        disk=$(xe vdi-create sr-uuid="$sr" name-label="$name-seed" type=user virtual-size="$(stat -c %s seed.iso)")
        xe vm-param-set uuid="$vm" other-config:seed-vdi="$disk"
        echo CHANGED
    fi
    test -z "$vbd"
    xe vdi-import uuid="$disk" filename="$stage/seed.iso" format=raw
    xe vm-param-set uuid="$vm" other-config:seed-sha256="$wanted"
    echo CHANGED
else
    disk=$(xe vm-param-get uuid="$vm" param-name=other-config param-key=seed-vdi)
fi
if [ -z "$vbd" ]; then
    xe vbd-create vm-uuid="$vm" vdi-uuid="$disk" device=1 type=Disk mode=RO bootable=false other-config:owner=true >/dev/null
    echo CHANGED
else
    test "$(xe vbd-param-get uuid="$vbd" param-name=vdi-uuid)" = "$disk"
fi
# The guest reads its sources and extra xo-server configuration from
# xenstore at boot; xenstore-data only reaches the guest when it starts.
current() {
    xe vm-param-get uuid="$vm" param-name=xenstore-data param-key="vm-data/$1" 2>/dev/null || true
}
if [ "$(current xo-repo)" != "$repo" ] || [ "$(current xo-branch)" != "$branch" ] || [ "$(current xo-node)" != "$node" ] || [ "$(current xo-config)" != "$config" ]; then
    if [ "$(xe vm-param-get uuid="$vm" param-name=power-state)" = running ]; then
        xe vm-shutdown uuid="$vm"
    fi
    test "$(xe vm-param-get uuid="$vm" param-name=power-state)" = halted
    xe vm-param-set uuid="$vm" xenstore-data:vm-data/xo-repo="$repo" xenstore-data:vm-data/xo-branch="$branch" xenstore-data:vm-data/xo-node="$node" xenstore-data:vm-data/xo-config="$config"
    echo CHANGED
fi
if [ "$(xe vm-param-get uuid="$vm" param-name=other-config param-key=auto_poweron 2>/dev/null || true)" != true ]; then
    xe vm-param-set uuid="$vm" other-config:auto_poweron=true
    echo CHANGED
fi
case "$(xe vm-param-get uuid="$vm" param-name=power-state)" in
    halted) xe vm-start uuid="$vm"; echo CHANGED;;
    running) :;;
    *) echo "Unexpected $name power state" >&2; exit 1;;
esac
