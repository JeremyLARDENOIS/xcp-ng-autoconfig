# Administration VPN

If the inventory has encrypted variables, also pass `--ask-vault-pass` when
running this playbook. This is separate from local sudo's `--ask-become-pass`.
See [inventory secrets with Vault](xoa.md#prepare-credentials).

`ansible/playbooks/vpn.yml` deploys administration VPN access after the
[initial infrastructure setup](setup.md). It configures the XCP-ng host, its existing router
VM, the keys and profiles of every declared client and, by default, the Ubuntu
workstation running Ansible. An optional intersite
tunnel joins a pair of existing site LANs. No DNS service or public XAPI
restriction is introduced by this playbook.

## Requirements

- Complete `setup.yml` first: the private LAN and router must already work.
- Keep public SSH/bastion access available during deployment.
- The workstation uses Ubuntu and NetworkManager.
- Address validation on the controller requires `ansible.utils` and `netaddr`.

Install missing controller dependencies in the environment running Ansible:

```sh
ansible-galaxy collection install -r ansible/requirements.yml
sudo apt install python3-netaddr
```

On Ubuntu with sudo-rs, this playbook selects the already installed `sudo.ws`
when available to avoid an incompatible password prompt. It does not change
system alternatives. See the [upstream issue](https://github.com/trifectatechfoundation/sudo-rs/issues/1461).

## Inventory

Enable the VPN only on the first host being tested:

```yaml
admin_vpn:
  address: 10.91.1.1/24
  endpoint: 203.0.113.10
  clients:
    alice:
      address: 10.91.1.10/32
```

Replace the endpoint with the host's public IPv4 address. Use a distinct
administration subnet without overlapping existing workstation routes or the
site LAN. Clients get private LAN access; VPN access does not grant XOA
or SSH credentials. See [Clients](#clients) to add or revoke people.

Name the client used by the workstation running Ansible, for example in
`private/group_vars/xcpng/vars.yml`:

```yaml
vpn_workstation_client: alice
```

Without this variable, the workstation is not configured; the infrastructure
and every client profile still are.

## Run

From the repository root:

```sh
ansible-playbook -i private/hosts.yml ansible/playbooks/vpn.yml --limit host01 --ask-become-pass
```

In order, the playbook reconciles the client keys on the controller, configures
UDP 51821 forwarding and a return route on Dom0, configures the router VPN with
one peer per active client and its firewall, exports the gateway public key,
activates the NetworkManager profile locally, then writes every client profile.
It reuses the shared router firewall role; it does not redeploy the router or XOA.

To configure only the infrastructure and skip all workstation installation,
key generation and profile activation:

```sh
ansible-playbook -i private/hosts.yml ansible/playbooks/vpn.yml --limit host01 -e vpn_configure_workstation=false
```

In that mode, client keys are still generated on the controller when needed
(`wireguard-tools` must then already be installed) and client profiles are
still written. `vpn_configure_workstation` defaults to `true`.

Check mode is available once every active client has a public key:

```sh
ansible-playbook -i private/hosts.yml ansible/playbooks/vpn.yml --limit host01 --check --ask-become-pass
```

It does not generate keys or profiles. After adding a client, use the normal
command instead; key validation will otherwise fail before infrastructure changes.

## Clients

`admin_vpn.clients` is the only source of truth for who can connect. Each
entry is a person or device with a lowercase name and its own /32 address in
the administration network. Every run makes the gateway match it exactly:
peers that are not listed are removed live, without interrupting the other
clients. Only `address` and the optional `public_key` are accepted per entry.

```yaml
admin_vpn:
  clients:
    alice:
      address: 10.91.1.10/32
    bob:
      address: 10.91.1.11/32
      public_key: BOB_PUBLIC_KEY_GENERATED_ON_HIS_DEVICE=
```

### Add someone

1. Add an entry with an unused address. Addresses and public keys must be
   unique. Reusing the address of a removed client is safe: access is bound to
   the key, but older logs will show the same address for both people.
2. Choose who generates the key pair:
   - by default, the controller generates it under
     `private/wireguard/clients/INVENTORY_HOST/NAME.key`;
   - with `public_key`, the person runs `wg genkey | tee priv | wg pubkey` on
     their device and sends only the public key. No private key is stored
     on the controller.
3. Run the playbook (infrastructure only is enough):

   ```sh
   ansible-playbook -i private/hosts.yml ansible/playbooks/vpn.yml --limit host01 \
     -e vpn_configure_workstation=false --ask-vault-pass
   ```

4. Send `private/wireguard/clients/INVENTORY_HOST/NAME.conf` through a private
   channel. It is a `wg-quick` profile, also importable in the WireGuard apps
   and with `nmcli connection import type wireguard file NAME.conf`. For a
   client with `public_key`, the person replaces the `PrivateKey` placeholder
   with their own key.

The profile routes only the site LAN, the administration network and, with an
intersite tunnel, the remote LAN. Internet traffic and DNS stay unchanged.

### Revoke someone

Remove the entry, then run the same command. The gateway drops the peer
immediately and the controller deletes that client's key, public key and
profile. Adding the client again later always creates a new key pair, so a
leaked profile stays unusable; send the new profile.

A revoked profile left on someone's device cannot connect anymore: the
gateway no longer knows its key. Keep the inventory under version control to
know who had access and when.

To rotate a client's key without revoking it, delete its `.key` file (or
change its `public_key`) and rerun the playbook.

### Access model

All active clients have the same access: the site LAN, SSH and HTTPS on
the private host address, SSH to the router and, with an intersite tunnel,
the remote LAN. Firewalls authorize the whole administration network: on
`wg-admin`, WireGuard only accepts a packet whose source is the /32 of the
peer that sent it, so only active clients can use these addresses. Limited
per-client profiles are not implemented.

## Optional intersite connection

Keep `admin_vpn` on the entry site only. To reach the second site through the
same client profiles, configure reciprocal `site_vpn` mappings on both
inventory hosts, for example:

```yaml
host01:
  # Existing host and admin_vpn settings remain here.
  site_vpn:
    address: 10.90.0.1/30
    endpoint: 203.0.113.10
    peer: host02
host02:
  # Existing host settings remain here; no admin_vpn is required.
  site_vpn:
    address: 10.90.0.2/30
    endpoint: 198.51.100.20
    peer: host01
```

Replace both example endpoints with the hosts' public IPv4 addresses. Select
both hosts in the same run: their separate gateway keys must be prepared before
either peer configuration can be installed. Do not limit this run to one member.

```sh
ansible-playbook -i private/hosts.yml ansible/playbooks/vpn.yml --ask-become-pass
```

The contract is checked first, including paired hosts, endpoints and configured
network overlap. The gateways check existing routes, preserve their own keys,
exchange only public keys and start `wg-sites`. Dom0 forwards UDP 51820 only
from the peer's public IP. Existing Internet NAT and the administration VPN stay
in place. The workstation's existing profile gains the remote LAN destination;
its normal Internet route and DNS stay unchanged. Pass
`vpn_configure_workstation=false` to update infrastructure only.

The transport routes the two LANs without merging pools or moving VM interfaces.
TCP and UDP traffic on all ports is allowed in both directions between the paired
private LANs, including the hosts' private addresses. Active VPN clients
can reach the remote LAN, and private ICMP diagnostics are allowed. Other new
intersite flows are refused. Destination services must be listening and their own
firewalls must allow the traffic. Routes and WireGuard AllowedIPs include the remote
administration network where needed so replies return through the entry site.
LAN and administrator addresses are not translated between sites.

When the tunnel is down, private remote destinations are refused on the public
exit path, including traffic generated by a router or Dom0. Removing `site_vpn`
from inventory does not uninstall an existing transport or its firewall rules.
Changing fields reconciles the managed routes and rules; inspect before removing
the feature. The existing bridge/toolstack recovery limitation still applies.

### Validate the intersite path

For the example remote LAN, use the existing VPN profile:

```sh
ip -4 route get 10.20.2.254
ssh root@10.20.2.254
```

On either router, inspect `sudo wg show wg-sites latest-handshakes` and its
routes without displaying private configuration. In XOA, add the second pool
using the host's private `.254` address and verify the host identity. Test a
real transfer such as importing a small disposable template; API login alone
does not prove that transfer URLs and MTU work. If a returned URL targets an
unreachable address, stop and diagnose rather than exposing the public API.

Test a tunnel outage while preserving public SSH access. The entry site's local
resources and the workstation's normal Internet connection should still work;
remote private access should fail. Repeat the playbook for idempotence and test
recovery after reboot without rerunning Ansible as a repair step.
An entry-site outage interrupts VPN access to both sites: a second entry and
automatic failover are not provided here.

## Keys and profile

Client keys are stored as plaintext in
`private/wireguard/clients/INVENTORY_HOST/NAME.key`, mode `0600`, in `0700`
directories ignored by Git, next to `NAME.pub` and the generated `NAME.conf`.
Existing nonempty keys are preserved; absent or empty keys are generated with
`wg genkey` by a local script, so they never appear in Ansible output. The
directory only holds files of active clients: other files are deleted on
each run. Preserve it: replacing a private key changes the client identity.

For `vpn_workstation_client`, activation also stores the private key in a root-owned `0600` NetworkManager
keyfile under `/etc/NetworkManager/system-connections/xa-....nmconnection`.
Deleting the repository copy alone does not remove or revoke that profile.
NetworkManager autoconnects it; only the site LAN and administration subnet are
routed through the VPN. Internet default routes and workstation DNS are unchanged.

The router generates its own private key under `/etc/wireguard/admin.key` and
uses `/etc/wireguard/wg-admin.conf`. Its private key stays inside the VM.
Only its public key is exported to `private/wireguard/sites/INVENTORY_HOST.pub`.
The host forwards UDP 51821 to the router. Private client source addresses are
preserved; return paths use the router, with no private NAT.

## Verification

For the example site LAN, run on the workstation:

```sh
nmcli -f NAME,TYPE,DEVICE connection show --active
ip -4 route get 10.20.1.254
ssh root@10.20.1.254
```

The private route must use an `xa-...` interface. Open `https://10.20.1.2` for
XOA without an SSH tunnel and check ordinary Internet access still works.
On the router, inspect `sudo wg show wg-admin latest-handshakes` and
`sudo nft list table inet xcpng_router`. Do not dump private key configuration.
Repeat the same VPN playbook to verify zero changes.

On the router, `sudo wg show wg-admin peers` must list exactly the active
clients' public keys.

Local syntax checks and mocked scenarios do not prove real connectivity.
Reboot recovery and restoration after the last VM or toolstack stops remain
unvalidated. Limited per-client profiles are not implemented yet.

## Revocation and rollback

To revoke a client, see [Revoke someone](#revoke-someone). Run it through
public SSH with `-e vpn_configure_workstation=false` when revoking the
workstation's own client. Removing the whole `admin_vpn` mapping skips roles
and does not uninstall existing resources.

On a revoked workstation, disable autoconnect for the corresponding profile with
`nmcli connection modify NAME connection.autoconnect no`, then
`nmcli connection down NAME`. Do not rerun local activation for a revoked device.

### Migrating from the single-device format

The former `admin_vpn.client_address` / `client_enabled` keys are rejected.
Replace them with a `clients` entry and move the existing key so the device
keeps its identity:

```sh
install -d -m 0700 private/wireguard/clients/host01
mv private/wireguard/admin.key private/wireguard/clients/host01/alice.key
mv private/wireguard/admin.pub private/wireguard/clients/host01/alice.pub
```

The intersite tunnel now routes the whole remote administration network
instead of a single /32; rerun the playbook on both sites.
Full server uninstallation is not automated. Public SSH remains the recovery path.

## Sources

- [WireGuard quick start](https://www.wireguard.com/quickstart/)
- [wg-quick documentation](https://git.zx2c4.com/wireguard-tools/about/src/man/wg-quick.8)
