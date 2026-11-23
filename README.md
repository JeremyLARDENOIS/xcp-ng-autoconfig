# XCP-ng autoconfig

Automation for independent XCP-ng hosts. The initial goal is to create an
internal network, deploy a router VM, and deploy Xen Orchestra (appliances or
builds from sources).

Technologies:

- Ansible for host and guest configuration.
- Terraform for virtual resources.
- Bash for small utility scripts.
- Rust for substantial decision logic when needed.

The [setup playbook documentation](docs/setup.md) covers the implemented steps:
creating an internal network, importing a generic Debian template and configuring
a router VM. Keep real configuration, secrets and working
notes outside version control.

## Planned deployment change

The current VM preparation from the official Debian cloud image is a temporary
approach for validating the initial infrastructure. It should eventually be
replaced by deploying from a prebuilt, versioned XCP-ng template with the common
packages and guest tools already installed. That template may be built separately
with Packer. Cloud-init will still supply instance-specific settings, and Ansible
will configure services after deployment.

## Getting started

`site.yml` gives each host a router VM with one interface per LAN. On a fresh
host, Dom0 is the router's uplink and provides Internet NAT; on an existing
routed network, the router plugs into that network instead. LANs are isolated
from each other unless explicitly allowed, and Dom0 is never on a LAN.

### Requirements

- XCP-ng 8.3 hosts accessible over SSH as `root`.
- Ansible, `curl`, OpenSSH, `genisoimage` and checksum utilities installed on the workstation.
- An SSH key available on that workstation; use an SSH agent for encrypted keys.

Run the following commands from the repository root.

### Prepare the inventory

```sh
mkdir -p private
cp ansible/inventory/hosts.example.yml private/hosts.yml
```

Replace the example `ansible_host` values with your addresses or SSH aliases,
set `template_sr_uuid` to the destination Local storage SR UUID on each host,
and describe each router (uplink and LANs) in its `router` mapping. The
`private/` directory is ignored by Git. Verify SSH connectivity and host keys
before running Ansible.

### Run the setup

Start with one inventory host, such as `host01`:

```sh
ansible-playbook -i private/hosts.yml ansible/playbooks/site.yml --limit host01 --check
ansible-playbook -i private/hosts.yml ansible/playbooks/site.yml --limit host01
```

Run it again: no changes should be reported. Repeat for other inventory hosts
after verifying the first result. See the [setup procedure](docs/setup.md) for
the inventory model, verification and the migration from the former
single-network layout.

The same playbook deploys XOA, an [administration VPN](docs/vpn.md) with
per-client access to chosen LANs, and an optional intersite tunnel between two
sites. Once XOA runs, the [XOA configuration playbook](docs/xoa.md) registers
the pools; keep its credentials in inventory-relative Ansible Vault files, and
pass `--ask-vault-pass` to every playbook loading that inventory.

## Project layout

- `ansible/playbooks/`: entry points; `site.yml` converges the hosts, `xoa.yml` registers pools in XOA, `legacy-cleanup.yml` removes the former layout.
- `ansible/roles/`: implementation of each setup step.
- `ansible/inventory/`: generic inventory examples.
- `docs/`: user documentation.

Run Ansible from the repository root so it loads `ansible.cfg` and finds the roles.
