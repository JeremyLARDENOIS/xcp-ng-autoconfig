# Set up an XCP-ng host

`ansible/playbooks/site.yml` converges each XCP-ng host to its inventory model:
the XCP-ng networks, the Dom0 uplink of a fresh host, a router VM, one router
interface per LAN and the router firewall. The same router works in two modes:

```
dom0 uplink (fresh host)                       routed uplink (existing network)

Internet                                       existing XCP-ng network (PIF/VLAN)
   | physical interface                               |
 [Dom0] NAT, port forwards                            |
   | xcpng-uplink (transit, no PIF)                   |
 [router-v2] ---------- same configuration ---- [router-v2]
   |-- lan-prod (internal network)
   |-- lan-lab  (internal network)
```

Dom0 is never on a LAN: VMs reach it only through the router firewall. LANs
are isolated from each other unless explicitly allowed.

The same playbook deploys Xen Orchestra (below), the administration VPN and the
intersite tunnel ([VPN documentation](vpn.md)). Use tags to run a part only:
`network`, `xoa`, `vpn` or `workstation`.

## Requirements

- XCP-ng 8.3 single-host pools accessible over SSH as `root`.
- A mounted ext SR on each host.
- Ansible, Bash, `curl`, OpenSSH, `genisoimage`, `sha512sum` and `sha256sum` on the workstation.
- Workstation Internet access and space to cache the RAW image.
- SR space for both the staged image and imported disk, plus 1 GiB.

Dom0 tasks use Ansible's `raw` module, so the host does not need a compatible
Python interpreter. Run all commands from the repository root so Ansible loads
`ansible.cfg`. If the inventory has encrypted variables, also pass
`--ask-vault-pass`. See [inventory secrets with Vault](xoa.md#prepare-credentials).

## Prepare the inventory

```sh
mkdir -p private
cp ansible/inventory/hosts.example.yml private/hosts.yml
```

Set `ansible_host` to each host's address or SSH alias, and `template_sr_uuid`
to its destination Local storage SR UUID:

```sh
xe sr-list params=uuid,name-label,type,content-type
```

Verify SSH access and host keys before proceeding. Use an SSH agent for
encrypted keys. Transfers use the inventory host address, user and port;
configure other SSH options in your SSH configuration, since Ansible-only SSH
arguments are not forwarded to `scp`. Keep real configuration and secrets in
the ignored `private/` directory.

Set `router_ssh_public_key_file` to your public key and `router_dns_servers` to
external resolvers. Each host then describes its router:

```yaml
host01:
  router:
    uplink:
      network: dom0          # or the name-label of an existing XCP-ng network
      address: 10.20.0.2/30  # router side of the uplink
      gateway: 10.20.0.1     # Dom0 (dom0 mode) or the upstream router
    networks:
      prod:
        address: 10.20.1.1/24
      lab:
        address: 10.20.3.1/24
        internet: false
    allow:
      - {from: prod, to: lab}
```

| Setting | Meaning |
|---|---|
| `uplink.network` | `dom0` for a fresh host; otherwise the exact name-label of an existing network. |
| `uplink.address`, `uplink.gateway` | Router address and next hop. In `dom0` mode they form a private transit network and the gateway is Dom0's address. |
| `uplink.nat` | Routed mode only: masquerade the LANs behind the router's address when the upstream router has no route to them. Default `false`. |
| `uplink.bastion` | Routed mode only: SSH jump host used to reach the router, such as `admin@jump.example.com:22`. Default: direct SSH. |
| `uplink.ssh_sources` | Routed mode only: networks allowed to SSH to the router. Default `[0.0.0.0/0]`. In `dom0` mode only Dom0 can. |
| `networks.NAME.address` | Router address and prefix on that LAN; VMs use it as their gateway. Names use 1 to 10 lowercase letters or digits. |
| `networks.NAME.internet` | Allow the LAN to open connections through the uplink. Default `true`. |
| `allow` | LAN-to-LAN flows: `from` may open connections to `to`; replies are allowed. |

The playbook stops before changing anything if a setting is unknown, an
address is not a usable host address, or two networks overlap. Use distinct
subnets on each site; the intersite VPN routes them together. The settings of
the former single-network layout (`bootstrap_host_address`, `router_address`,
`xoa_address`, `https_forward_address`) are rejected: see
[Migrate from the single-network layout](#migrate-from-the-single-network-layout).

## Run

Start with one inventory host:

```sh
ansible-playbook -i private/hosts.yml ansible/playbooks/site.yml --limit host01 --check
ansible-playbook -i private/hosts.yml ansible/playbooks/site.yml --limit host01
```

Check mode validates the model and reads host state without creating resources.
It cannot reach a router that does not exist yet. Repeat the apply command: the
second run should report no changes. Verify the first host before others. Do
not run concurrent setups against the same pool or local image cache.

Plays run in this order: model validation, XCP-ng networks, Dom0 uplink (`dom0`
mode only), Debian template, router VM, router bootstrap checks, LAN interfaces,
routing and firewall, XOA, then the [VPN](vpn.md) plays.

## XCP-ng networks

The `xcp_networks` role creates internal networks (no PIF) tagged
`other-config:xcpng-autoconfig`:

- `xcpng-uplink` with bridge `xcpng-uplink`, in `dom0` mode;
- `lan-NAME` for each declared LAN.

A network with the same name but without the project tag is never adopted: the
playbook stops. In routed mode, the uplink network must already exist exactly
once. LAN networks removed from the inventory are destroyed after the router
interface is removed, only if no other VM uses them; otherwise the playbook
names those VMs and stops.

```sh
xe network-list other-config:xcpng-autoconfig=lan params=uuid,name-label,bridge
```

## Dom0 uplink

In `dom0` mode, the `host_gateway` role installs `/usr/local/sbin/xcpng-gateway`,
its settings in `/etc/xcpng-autoconfig/gateway.conf` and
`xcpng-gateway.service`, which reapplies them at boot after XAPI. It:

- attaches `xcpng-uplink` to Dom0 and assigns the gateway address;
- routes every LAN through the router, recording the routes it owns in
  `/var/lib/xcpng-autoconfig/gateway-routes` and refusing to replace foreign ones;
- masquerades the router and the LANs with `internet: true` on the default-route
  interface; other LANs get no Internet access;
- drops everything else arriving on `xcpng-uplink`, so VMs cannot reach Dom0
  services;
- applies the port forwards: the WireGuard ports of the [VPN](vpn.md) and the
  optional [public port forwards](#optional-public-port-forwarding);
- accepts from the router side only the flows the model allows: HTTPS from XOA
  (local or intersite) and SSH/HTTPS from VPN administrators;
- drops IPv6 forwarding on the transit bridge.

It owns only the `XCPNG-GW-FWD`, `XCPNG-GW-OUT`, `XCPNG-GW-IN`, `XCPNG-GW-NAT`
and `XCPNG-GW-DNAT` chains and their jumps; each chain is rewritten as a whole
when the inventory changes. The rest of the host firewall is not modified.

```sh
systemctl status xcpng-gateway.service --no-pager
ip -4 -br address show xcpng-uplink
ip -4 route show dev xcpng-uplink
iptables -S XCPNG-GW-FWD
iptables -t nat -S XCPNG-GW-NAT
```

A successful oneshot service shows as active (exited). If another service
reloads the firewall later, run `systemctl restart xcpng-gateway.service`.

## Debian template

The `debian_template` role imports an unmodified Debian 13 cloud image into an existing ext SR.
No packages are installed in the image. It is not resized, converted or booted.
The template has no VIF, site address, injected account, key or cloud-init seed.
Guest configuration and additional packages come later.

The source is `debian-13-generic-amd64-20250811-2201.raw` from the official
Debian cloud image directory. Its SHA512 is verified against the manifest fetched
over HTTPS; detached signatures are not verified. The file is imported directly
with `xe vdi-import format=raw`, without altering its contents.

The source and checksums are cached under
`private/templates/debian-13-cloud-20250811-2201-raw-v1/`.
The XAPI template is named `debian-13-cloud-20250811-2201-raw-v1`, with 1 vCPU,
1 GiB RAM and UEFI firmware without Secure Boot. Its virtual disk retains the
source RAW image size. The future router's 8 GiB disk will be handled at deployment.

A distinct template identity separates this unmodified RAW source from any
previous customized template. Existing templates and experimental VMs are not
deleted or overwritten.

### Verify the template and test a clone

Repeat the setup: the disk must not be reimported or duplicated. On the host:

```sh
xe template-list name-label=debian-13-cloud-20250811-2201-raw-v1 params=uuid,name-label
xe vif-list vm-name-label=debian-13-cloud-20250811-2201-raw-v1
```

The VIF list should be empty. Successful import is not proof of successful boot.
To test, replace `TEMPLATE_UUID` with the reported UUID:

```sh
xe vm-clone uuid=TEMPLATE_UUID new-name-label=debian-template-test
```

Record the returned clone UUID:

```sh
xe vm-start uuid=CLONE_UUID
xe vm-list uuid=CLONE_UUID params=power-state,dom-id
```

Inspect the console in XO Lite. Check that Debian reaches the login prompt and
stays running. This clone has no network or account seed; no guest credentials
are supplied. Site-specific cloud-init configuration, SSH and guest identity
regeneration will be tested when a seeded clone is introduced.
Do not start the template itself. Record console output if boot fails.

After validation, remove only the disposable clone:

```sh
xe vm-shutdown uuid=CLONE_UUID force=true
xe vm-uninstall uuid=CLONE_UUID
```

Skip shutdown if it already stopped. Verify the clone identity and disks before
confirming removal. Keep the source template intact.

## Retry and staging files

The role records completed imports and checks template conversion on every run. An
interruption before conversion can be resumed without creating another object.
Unowned objects and changed source checksums cause failure rather than overwrite.
An interruption between creation and ownership recording may require inspection.
Remote staging files remain under
`/var/run/sr-mount/SR_UUID/.xcpng-autoconfig-template/` for retry. Remove them only
after validation, with no import running; preserve the cached source and checksums.

References: [Debian cloud images](https://wiki.debian.org/Cloud) and
[XCP-ng xe commands](https://docs.xcp-ng.org/appendix/cli_reference/).

## Deploy the router VM

Install `genisoimage` on the workstation (for example, `sudo apt install genisoimage`
on Debian or Ubuntu). It creates a small CIDATA ISO containing NoCloud user data,
metadata and network configuration. The ISO is imported as a read-only seed disk
on the existing ext SR; no ISO SR or image customization is required. See
[cloud-init NoCloud documentation](https://cloudinit.readthedocs.io/en/26.1/reference/datasources/nocloud.html).

The project VM is named `router-v2`. It is installed from the Debian template
with `xe vm-install`, its root disk grows to 8 GiB, and it gets one interface
(device 0) on the uplink network before first boot. Cloud-init configures only
that interface, renamed `uplink`, with the static address, default route and
DNS resolvers from the inventory, and creates the `debian` SSH user with your
key and passwordless sudo. Root SSH and password authentication are disabled.

Local seed files are stored in `private/routers/INVENTORY_HOST/`. Changing the
seed after first boot is rejected rather than silently reconfiguring the guest:
everything after bootstrap is configured by Ansible. Unowned VMs named
`router-v2` are rejected. The pool auto-power-on flag is also enabled; other VMs
already marked for auto-power-on may therefore start on future host boots.

The next play reaches the router over SSH, through Dom0 in `dom0` mode, or
directly (or through `uplink.bastion` as ProxyJump) in routed mode. XCP-ng 8.3
restricts Dom0 SSH forwarding to Dom0 itself, so ProxyJump through Dom0 is
refused: Ansible opens a plain SSH session to Dom0 instead and relays the
connection with a small Python script
(`ansible/roles/site_model/files/ssh-relay.py`), leaving the Dom0 SSH hardening
unchanged. It waits for cloud-init and checks DNS and HTTP access to
`deb.debian.org`. New guest SSH host keys are accepted on first contact;
changed host keys are rejected.

## LAN interfaces

The `router_interfaces` role gives the router one interface per LAN:

1. On Dom0, it removes the interfaces of LANs dropped from the inventory and
   creates the missing ones on the `lan-NAME` networks.
2. In the guest, it writes `/etc/systemd/network/20-xcpng-lan-NAME.link`, which
   names the interface `lan-NAME` from its MAC address, and
   `20-xcpng-lan-NAME.network`, which assigns the router address.
3. It plugs the new interfaces into the running router, names them, reloads
   systemd-networkd and waits for each address.

Names never depend on the order of `ethN` devices. If XAPI refuses to plug or
unplug an interface while the router runs (no guest agent), the router is
stopped or rebooted cleanly once and the play waits for it. A VM can have a
limited number of interfaces; the playbook stops when no slot is left.

```sh
ip -br address    # in the router: uplink, lan-prod, lan-lab...
networkctl
```

## Routing and firewall

The `router_network` role enables IPv4 forwarding, disables IPv6 forwarding and
ICMP redirects, and loads the `inet xcpng_router` nftables table through
`xcpng-router-firewall.service`. Other tables are preserved.

- Input: replies, ICMP, SSH from the allowed sources on `uplink` and from VPN
  administrators, and the WireGuard ports; everything else is dropped,
  including from the LANs.
- Forward, default drop:
  - each LAN only forwards packets from its own subnet (anti-spoofing);
  - LANs with `internet: true` may open connections through `uplink`, but never
    to the transit network in `dom0` mode, so Dom0 stays unreachable;
  - `allow` entries open one direction between two LANs;
  - the optional port forwards are allowed to their targets;
  - XOA may reach Dom0 HTTPS, and Dom0 may reach XOA HTTPS (health check and
    SSH tunnel);
  - VPN clients and the intersite tunnel get exactly the flows described in the
    [VPN documentation](vpn.md).
- NAT: none in `dom0` mode (Dom0 masquerades, so VMs keep their addresses up to
  Dom0); in routed mode, only with `uplink.nat: true`.

```sh
sudo nft list table inet xcpng_router
systemctl status xcpng-router-firewall.service --no-pager
```

To test, attach a VM to `lan-prod` with an unused static address, the router
LAN address as gateway and an external DNS resolver; check an HTTP request to
`http://deb.debian.org/debian/` and that it cannot reach Dom0's transit address.

## Deploy Xen Orchestra

`xoa` lists the Xen Orchestra instances of a host, each on one of its LANs.
Leave it empty or out for none. Each instance runs in its own VM `xo-NAME`,
marked as project-owned:

```yaml
host01:
  xoa:
    - name: main
      network: prod
      address: 10.20.1.2/24
    - name: feat                 # built from sources
      network: lab
      address: 10.20.3.5/24
      branch: my-feature
```

Names use lowercase letters, digits and dashes; addresses are unique. Removing
an instance from the list leaves its VM untouched: the play reports it, to be
removed manually once its data is no longer needed. An instance cannot switch
between the appliance and sources: remove its VM first, or use another name.

### Official appliance

An instance without `repo` or `branch` imports the official appliance on the
template SR, attaches its interface to `lan-NAME` and sets its static address,
the router LAN address as gateway and the first `router_dns_servers` entry
through the documented `xenstore-data` parameters. Moving the interface or
changing the address needs a halted appliance: a running one is shut down
cleanly, reconfigured and started again. See the
[official deployment documentation](https://docs.xen-orchestra.com/xoa/).

The official `https://xoa.io/xva` endpoint is mutable. The first downloaded
image is retained in `private/xoa/` and used for every instance, and a local
SHA-256 verifies cache and transfer integrity; it does not authenticate the
image against a publisher signature. No appliance update or replacement occurs
automatically.

The appliance of the former single-instance layout, `xoa-v1`, is renamed and
kept as the first appliance instance of the list that has no VM yet, with its
data.

In `dom0` mode, the play waits until Dom0 reaches XOA over HTTPS, then prints
an SSH tunnel through Dom0:

```sh
ssh -N -L 8443:10.20.1.2:443 root@host01.example.com
```

Open `https://localhost:8443`, or `https://10.20.1.2` through the
[administration VPN](vpn.md). Verify the appliance certificate through a
trusted path before entering credentials. The initial web account is
`admin@admin.net` with password `admin`; create your own administrator and
remove the default account immediately. Then register the pools with
[xoa.yml](xoa.md).

### Build from sources

An instance with `repo` or `branch` is built from the Xen Orchestra sources,
for instance to test a branch or a fork. Either one is enough; the other
defaults to `https://github.com/vatesfr/xen-orchestra.git` or `master`. The
repository must be an HTTPS URL; the branch can also be a tag.

For a one-off run, environment variables or `-e` override the sources of one
instance: the only instance of the host, or the one named by `XOA_INSTANCE`
(`xoa_instance`), required when a host runs several. Hosts without that
instance are unaffected.

```sh
XOA_SOURCES_BRANCH=my-feature \
  ansible-playbook -i private/hosts.yml ansible/playbooks/site.yml --tags xoa --limit host01
XOA_INSTANCE=feat XOA_SOURCES_REPO=https://github.com/me/xen-orchestra.git XOA_SOURCES_BRANCH=fix \
  ansible-playbook -i private/hosts.yml ansible/playbooks/site.yml --tags xoa
```

| Variable | Environment | Default |
|---|---|---|
| `xoa_instance` | `XOA_INSTANCE` | the only instance of the host |
| `xoa_sources_repo` | `XOA_SOURCES_REPO` | the instance's `repo` |
| `xoa_sources_branch` | `XOA_SOURCES_BRANCH` | the instance's `branch` |
| `xoa_sources_node_major` | | `24`, installed from NodeSource |
| `xoa_sources_memory_mib`, `xoa_sources_vcpus`, `xoa_sources_disk_gib` | | `4096`, `2`, `20`, applied at creation |

The role clones the [Debian template](#debian-template) with a cloud-init seed
(local files in `private/xo-sources/INVENTORY_HOST/NAME/`) that sets its
address, the `debian` user with the `router_ssh_public_key_file` key, the
[documented dependencies](https://docs.xen-orchestra.com/installation#from-the-sources)
and two services:

- `xo-sources-sync` reads the repository, branch and Node.js version that Dom0
  publishes in the VM's `xenstore-data`, and builds them in
  `/opt/xen-orchestra/builds/` when they differ from the current build. It
  needs Internet access from the instance's LAN. A failed build keeps the
  previous one;
- `xo-server` starts after it, as root, on HTTPS port 443 with a self-signed
  certificate created on first start (`/etc/xo-server/config.toml`).

Changing the repository or branch later shuts the VM down cleanly, updates its
`xenstore-data` and starts it again: it rebuilds before serving. Its
configuration (users, servers) is kept in Redis. To build the latest commit of
the same branch, run `sudo xo-sources-sync --update` in the VM. The first build
takes several minutes; in `dom0` mode the play waits for HTTPS up to an hour.
Follow it in the VM with `journalctl -fu xo-sources-sync`.

`config` adds TOML to `/etc/xo-server/config.toml`, after the HTTPS listener
and web UI mount the role sets; do not redefine `[http.mounts]` there. Like the
sources, it goes through `xenstore-data`: changing it restarts the VM, without
rebuilding. Example, for the Kubernetes proxy of the `vmk-master` branch:

```yaml
    - name: vmk
      network: prod
      address: 10.20.1.3/24
      branch: vmk-master
      config: |
        [rest-api]
        kubernetesProxyUrl = 'http://vmk-engine.example.com:30080'
```

The seed only applies at first boot: changing the network, address or SSH key
of an existing instance built from sources fails; remove its VM to redeploy it.
The initial web account is the same as the appliance's.

## Optional public port forwarding

In `dom0` mode, `port_forwards` publishes public ports of Dom0 to LAN VMs, and
`https_forward` is a shorthand for TCP 443:

```yaml
host01:
  https_forward: 10.20.1.10
  port_forwards:
    - {proto: udp, port: 53, to: 10.20.1.10}
    - {proto: tcp, port: 53, to: 10.20.1.10}
    - {proto: tcp, port: 80, to: 10.20.1.10, to_port: 8080}
```

`to` must belong to a declared LAN and cannot be the router or an XOA
instance; `to_port` defaults to `port`. Each protocol and port is forwarded
once. TCP 22 stays Dom0's SSH access and the WireGuard ports of the host are
reserved. Dom0 redirects the incoming public IPv4 traffic, and the router lets
it reach the VM: these are the only paths from the Internet to the LANs, so
iptables rules added by hand on Dom0 are bypassed. Replies go back through the
router and Dom0, so the VM sees the real client address. A forwarded TCP 443
serves the application instead of Dom0's HTTPS service, except for the public
address of the `site_vpn` peer when it is in `dom0` mode too: that Dom0 still
reaches XAPI, which cross-pool migrations need. Remove an entry and
rerun to stop publishing it. In routed mode, publish through the existing
network instead.

```sh
curl --connect-timeout 5 --max-time 10 \
  --resolve app.example.com:443:203.0.113.10 https://app.example.com/
```

Use fresh connections for these checks: existing NAT mappings can remain in
conntrack until they expire.

## Migrate from the single-network layout

Hosts deployed before this layout run `router-v1` on `private-net`, with Dom0 on
the LAN as `.254`. There is no in-place migration: remove that layout, then
deploy `site.yml`. VPN access and the intersite tunnel are down in between.

1. Back up the router WireGuard keys of each host to
   `private/backups/HOST-wg.tar` ([Keys](vpn.md#keys)). `site.yml` restores them,
   so existing client profiles and the intersite peer keep working.
2. List the VMs attached to `private-net`. Give the LAN that will host them the
   same subnet and router address (for example `prod: {address: 10.20.1.1/24}`),
   so nothing changes inside them. They lose connectivity from step 3 until
   step 5. A VM that relied on reaching Dom0 on its former `.254` address can no
   longer do so: Dom0 is not on any LAN anymore.
3. Remove the former layout from Dom0 on each host:

   ```sh
   ansible-playbook -i private/hosts.yml ansible/playbooks/legacy-cleanup.yml \
     -e confirm_legacy_cleanup=yes
   ```

   This removes `router-v1` and its disks, `xcpng-private-net.service`,
   `xcpng-admin-vpn.service`, `xcpng-sites-vpn.service`, their scripts,
   firewall chains, routes and state files, and Dom0's address on
   `private-net`. The network itself is kept while VMs use it. The Debian
   template and XOA are kept (`-e legacy_cleanup_xoa=true` also removes XOA).
4. Replace the former settings with the new model (`router`, `xoa`,
   `https_forward`, client `networks`, `site_vpn.networks`), then run
   `site.yml` on all hosts. It moves XOA to its LAN.
5. Move the remaining VMs to their LAN, live when XAPI allows it, and destroy
   `private-net` once only snapshots or templates no longer reference it:

   ```sh
   ansible-playbook -i private/hosts.yml ansible/playbooks/legacy-cleanup.yml \
     -e confirm_legacy_cleanup=yes -e legacy_cleanup_lan=prod
   ```

   A VM that XAPI refuses to move live is reported: shut it down and rerun.
   Snapshots keep referencing `private-net`; the network stays, unused, until
   they are deleted.
6. Start the VMs that were shut down and check their connectivity.
7. Re-register the pools in XOA with their new addresses
   ([xoa.yml](xoa.md#after-migrating-from-the-single-network-layout)), and send
   the regenerated VPN profiles to their owners when their routes changed.
