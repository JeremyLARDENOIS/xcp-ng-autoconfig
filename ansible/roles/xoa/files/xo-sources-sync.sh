#!/bin/bash
# Builds Xen Orchestra from the repository, branch and Node.js major version
# that Dom0 publishes in xenstore (vm-data/xo-*), and writes the xo-server
# configuration with the extra TOML of vm-data/xo-config (base64). Runs before
# xo-server at boot and rebuilds only when the sources change; --update
# rebuilds the latest commit.
# Each build goes to its own directory and replaces the current one only once
# it succeeded, so a failed build leaves the previous one in place.
set -euo pipefail
root=/opt/xen-orchestra
state=/var/lib/xo-sources/source
repo=$(xenstore-read vm-data/xo-repo)
branch=$(xenstore-read vm-data/xo-branch)
node_major=$(xenstore-read vm-data/xo-node)
wanted="$repo $branch node$node_major"

# Merged over the defaults of packages/xo-server/config.toml.
mkdir -p /etc/xo-server
{
    cat <<'EOF'
[[http.listen]]
port = 443
# Self-signed certificate created on first start.
autoCert = true
cert = '/etc/xo-server/certificate.pem'
key = '/etc/xo-server/key.pem'

[http.mounts]
'/' = '/opt/xen-orchestra/current/packages/xo-web/dist/'

EOF
    { xenstore-read vm-data/xo-config 2>/dev/null || true; } | base64 -d
} > /etc/xo-server/config.toml.new
mv /etc/xo-server/config.toml.new /etc/xo-server/config.toml

if [ "${1:-}" != --update ] && [ -e "$root/current" ] && [ "$(cat "$state" 2>/dev/null)" = "$wanted" ]; then
    exit 0
fi

if [ "$(node -p 'process.versions.node.split(".")[0]' 2>/dev/null || true)" != "$node_major" ]; then
    install -d -m 0755 /etc/apt/keyrings
    curl -fsSL https://deb.nodesource.com/gpgkey/nodesource-repo.gpg.key |
        gpg --dearmor --yes -o /etc/apt/keyrings/nodesource.gpg
    printf 'deb [signed-by=/etc/apt/keyrings/nodesource.gpg] https://deb.nodesource.com/node_%s.x nodistro main\n' "$node_major" \
        > /etc/apt/sources.list.d/nodesource.list
    apt-get update
    DEBIAN_FRONTEND=noninteractive apt-get install -y nodejs
fi
command -v yarn >/dev/null || npm install --global yarn

build="$root/builds/$(date +%Y%m%d%H%M%S)"
mkdir -p "$root/builds"
git clone --depth 1 --branch "$branch" -- "$repo" "$build"
cd "$build"
yarn
yarn build

restart=false
if systemctl is-active --quiet xo-server.service; then
    systemctl stop xo-server.service
    restart=true
fi
ln -sfn "$build" "$root/current.new"
mv -T "$root/current.new" "$root/current"
mkdir -p "$(dirname "$state")"
printf '%s\n' "$wanted" > "$state"
for old in "$root"/builds/*; do
    [ "$old" = "$build" ] || rm -rf "$old"
done
if [ "$restart" = true ]; then
    systemctl start xo-server.service
fi
echo "Built $(git -C "$build" rev-parse --short HEAD) from $repo $branch"
