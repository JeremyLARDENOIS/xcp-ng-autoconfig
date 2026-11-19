set -eu
# Arguments: MODE UPLINK_LABEL LAN_LABEL...
# Creates the project's internal networks and checks a routed uplink exists.
# Removal of LANs dropped from the inventory happens in router_interfaces,
# once the router no longer uses them.
mode=$1
uplink=$2
shift 2
description='Managed by xcp-ng-autoconfig'

single() {
    case "$1" in *,*) echo "Several XCP-ng networks are named $2" >&2; exit 1;; esac
}

# A network is ours when it carries the project tag. A network we created but
# could not tag (interrupted run) is adopted only if it is unused and keeps
# our description.
ensure_owned() {
    label=$1; role=$2; bridge=$3
    net=$(xe network-list name-label="$label" --minimal)
    single "$net" "$label"
    if [ -z "$net" ]; then
        if [ -n "$bridge" ]; then
            net=$(xe network-create name-label="$label" bridge="$bridge" name-description="$description")
        else
            net=$(xe network-create name-label="$label" name-description="$description")
        fi
        echo CHANGED
    fi
    tag=$(xe network-param-get uuid="$net" param-name=other-config param-key=xcpng-autoconfig 2>/dev/null || true)
    if [ -z "$tag" ] &&
       [ "$(xe network-param-get uuid="$net" param-name=name-description)" = "$description" ] &&
       [ -z "$(xe vif-list network-uuid="$net" --minimal)" ]; then
        xe network-param-set uuid="$net" other-config:xcpng-autoconfig="$role"
        tag=$role
        echo CHANGED
    fi
    if [ "$tag" != "$role" ]; then
        echo "Network $label exists but is not a project $role network; rename it or choose another name" >&2
        exit 1
    fi
    if [ -n "$(xe pif-list network-uuid="$net" --minimal)" ]; then
        echo "Network $label must stay internal (no physical interface)" >&2
        exit 1
    fi
    if [ -n "$bridge" ] && [ "$(xe network-param-get uuid="$net" param-name=bridge)" != "$bridge" ]; then
        echo "Network $label must use bridge $bridge" >&2
        exit 1
    fi
}

if [ "$mode" = dom0 ]; then
    # Dom0 addresses this bridge by name, so it is fixed.
    ensure_owned "$uplink" uplink xcpng-uplink
else
    net=$(xe network-list name-label="$uplink" --minimal)
    single "$net" "$uplink"
    if [ -z "$net" ]; then
        echo "Uplink network $uplink does not exist on this host" >&2
        exit 1
    fi
fi
for lan in "$@"; do
    ensure_owned "$lan" lan ''
done
