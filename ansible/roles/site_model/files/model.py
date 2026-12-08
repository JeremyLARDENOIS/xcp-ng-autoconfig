"""Validate one host's inventory model and print the derived facts as JSON.

Input: one JSON argument {"local": HOST, "peer": HOST or null}, where HOST
holds the inventory variables of an XCP-ng host (see raw_host below). The peer
is the other member of the intersite tunnel: both routers need each other's
networks and clients to build their routes and firewall rules.

Output: the facts consumed by the roles, including the router firewall rules,
the Dom0 gateway settings and the VPN client destinations. Any violation exits
non-zero with a message naming the faulty setting; nothing is changed anywhere.
"""
import ipaddress
import json
import re
import sys

LAN_NAME = re.compile(r'^[a-z][a-z0-9]{0,9}$')
XOA_NAME = re.compile(r'^[a-z][a-z0-9-]{0,19}$')
CLIENT_NAME = re.compile(r'^[a-z0-9][a-z0-9-]{0,30}$')
WG_KEY = re.compile(r'^[A-Za-z0-9+/]{43}=$')
SITES_PORT = 51820
ADMIN_PORT = 51821
# Ranges that can never be the public endpoint of a host behind Dom0.
NOT_PUBLIC = [ipaddress.IPv4Network(n) for n in (
    '0.0.0.0/8', '10.0.0.0/8', '100.64.0.0/10', '127.0.0.0/8', '169.254.0.0/16',
    '172.16.0.0/12', '192.168.0.0/16', '224.0.0.0/3')]


def public(ip):
    return not any(ip in net for net in NOT_PUBLIC)


class ModelError(Exception):
    pass


def fail(message):
    raise ModelError(message)


def check_keys(where, value, allowed):
    if not isinstance(value, dict):
        fail(f'{where} must be a mapping')
    unknown = sorted(set(value) - set(allowed))
    if unknown:
        fail(f'{where}: unknown setting(s) {", ".join(unknown)}')


def interface(where, value, max_prefix=30):
    if not isinstance(value, str) or '/' not in value:
        fail(f'{where} must be an IPv4 address with a prefix, such as 10.10.1.1/24')
    try:
        iface = ipaddress.IPv4Interface(value)
    except (ipaddress.AddressValueError, ipaddress.NetmaskValueError, ValueError):
        fail(f'{where} must be an IPv4 address with a prefix, such as 10.10.1.1/24')
    net = iface.network
    if net.prefixlen > max_prefix:
        fail(f'{where} must use a /{max_prefix} or larger network')
    if net.prefixlen < 31 and iface.ip in (net.network_address, net.broadcast_address):
        fail(f'{where} must be a usable host address of {net}')
    return iface


def address(where, value):
    try:
        return ipaddress.IPv4Address(value)
    except (ipaddress.AddressValueError, ValueError):
        fail(f'{where} must be an IPv4 address')


def boolean(where, value, default):
    if value is None:
        return default
    if not isinstance(value, bool):
        fail(f'{where} must be true or false')
    return value


def usable(net, ip):
    return ip in net and ip not in (net.network_address, net.broadcast_address)


def build(raw):
    """Validate the settings of one host, independently of its peer."""
    host = raw['host']
    router = raw.get('router')
    check_keys('router', router, ['uplink', 'networks', 'allow'])
    uplink = router.get('uplink')
    check_keys('router.uplink', uplink,
               ['network', 'address', 'gateway', 'nat', 'bastion', 'ssh_sources'])

    network_name = uplink.get('network')
    if not isinstance(network_name, str) or not network_name:
        fail('router.uplink.network must be "dom0" or the name of an existing XCP-ng network')
    mode = 'dom0' if network_name == 'dom0' else 'routed'
    up = interface('router.uplink.address', uplink.get('address'))
    gateway = address('router.uplink.gateway', uplink.get('gateway'))
    if not usable(up.network, gateway) or gateway == up.ip:
        fail(f'router.uplink.gateway must be another usable address of {up.network}')
    if mode == 'dom0':
        if not up.network.is_private:
            fail('router.uplink.address must be private when Dom0 is the uplink')
        for key in ('nat', 'bastion', 'ssh_sources'):
            if key in uplink:
                fail(f'router.uplink.{key} only applies to an existing routed network')
    nat = boolean('router.uplink.nat', uplink.get('nat'), False)
    bastion = uplink.get('bastion', '')
    if not isinstance(bastion, str):
        fail('router.uplink.bastion must be an SSH destination such as user@host:22')
    ssh_sources = uplink.get('ssh_sources', ['0.0.0.0/0'])
    if not isinstance(ssh_sources, list) or not ssh_sources:
        fail('router.uplink.ssh_sources must be a non-empty list of IPv4 networks')
    try:
        ssh_sources = [str(ipaddress.IPv4Network(s)) for s in ssh_sources]
    except (ipaddress.AddressValueError, ipaddress.NetmaskValueError, ValueError, TypeError):
        fail('router.uplink.ssh_sources must only contain IPv4 networks')
    if mode == 'dom0':
        # Dom0 is the only SSH bastion of a router behind it.
        ssh_sources = [f'{gateway}/32']

    networks = router.get('networks')
    if not isinstance(networks, dict) or not networks:
        fail('router.networks must define at least one LAN')
    lans = {}
    for name in sorted(networks):
        settings = networks[name]
        if not isinstance(name, str) or not LAN_NAME.match(name):
            fail(f'router.networks.{name}: names use 1-10 lowercase letters or digits, starting with a letter')
        check_keys(f'router.networks.{name}', settings, ['address', 'internet'])
        lan = interface(f'router.networks.{name}.address', settings.get('address'))
        if not lan.network.is_private:
            fail(f'router.networks.{name}.address must be private')
        lans[name] = {
            'name': name,
            'ifname': f'lan-{name}',
            'xcp_label': f'lan-{name}',
            'address': str(lan),
            'ip': str(lan.ip),
            'cidr': str(lan.network),
            'internet': boolean(f'router.networks.{name}.internet', settings.get('internet'), True),
        }

    allow = router.get('allow', [])
    if not isinstance(allow, list):
        fail('router.allow must be a list of {from, to} entries')
    flows = []
    for index, flow in enumerate(allow):
        check_keys(f'router.allow[{index}]', flow, ['from', 'to'])
        src, dst = flow.get('from'), flow.get('to')
        if src not in lans or dst not in lans or src == dst:
            fail(f'router.allow[{index}] must link two different networks among {", ".join(lans)}')
        if (src, dst) in flows:
            fail(f'router.allow[{index}] duplicates an earlier entry')
        flows.append((src, dst))

    def vm_address(where, value):
        ip = address(where, value)
        for lan in lans.values():
            net = ipaddress.IPv4Network(lan['cidr'])
            if ip in net:
                if not usable(net, ip) or str(ip) == lan['ip']:
                    fail(f'{where} must be a VM address, not the router or a reserved address')
                return str(ip), lan
        fail(f'{where} must belong to one of router.networks')

    # Xen Orchestra instances: the official appliance, or a build from sources
    # when repo or branch is set (the xoa role applies the defaults).
    raw_xoa = raw.get('xoa')
    if raw_xoa is None:
        raw_xoa = []
    if not isinstance(raw_xoa, list):
        fail('xoa must be a list of instances such as [{name: main, network: prod, address: 10.20.1.2/24}]')
    xoa = []
    for index, entry in enumerate(raw_xoa):
        where = f'xoa[{index}]'
        check_keys(where, entry, ['name', 'network', 'address', 'repo', 'branch', 'config'])
        name = entry.get('name')
        if not isinstance(name, str) or not XOA_NAME.match(name):
            fail(f'{where}.name must use 1-20 lowercase letters, digits or dashes, starting with a letter')
        if name in {x['name'] for x in xoa}:
            fail(f'{where}.name duplicates an earlier instance')
        where = f'xoa.{name}'
        for key in ('repo', 'branch', 'config'):
            if not isinstance(entry.get(key, ''), str):
                fail(f'{where}.{key} must be a string')
        lan_name = entry.get('network')
        if lan_name not in lans:
            fail(f'{where}.network must be one of {", ".join(lans)}')
        iface = interface(f'{where}.address', entry.get('address'))
        lan = lans[lan_name]
        if str(iface.network) != lan['cidr'] or str(iface.ip) == lan['ip']:
            fail(f'{where}.address must be an unused VM address of {lan["cidr"]} with the same prefix')
        if str(iface.ip) in {x['ip'] for x in xoa}:
            fail(f'{where}.address is already used by another instance')
        xoa.append({
            'name': name,
            'lan': lan_name,
            'xcp_label': lan['xcp_label'],
            'address': str(iface),
            'ip': str(iface.ip),
            'netmask': str(iface.netmask),
            'gateway': lan['ip'],
            'repo': entry.get('repo', ''),
            'branch': entry.get('branch', ''),
            'config': entry.get('config', ''),
        })

    # Public ports of Dom0 redirected to LAN VMs; https_forward is TCP 443.
    entries = []
    if raw.get('https_forward') not in (None, ''):
        entries.append(('https_forward', {'proto': 'tcp', 'port': 443, 'to': raw['https_forward']}))
    raw_forwards = raw.get('port_forwards')
    if raw_forwards is None:
        raw_forwards = []
    if not isinstance(raw_forwards, list):
        fail('port_forwards must be a list such as [{proto: udp, port: 53, to: 10.20.1.10}]')
    entries += [(f'port_forwards[{i}]', entry) for i, entry in enumerate(raw_forwards)]
    forwards = []
    for where, entry in entries:
        if mode != 'dom0':
            fail(f'{where} only applies when Dom0 is the uplink; publish through the existing network instead')
        check_keys(where, entry, ['proto', 'port', 'to', 'to_port'])
        proto = entry.get('proto')
        if proto not in ('tcp', 'udp'):
            fail(f'{where}.proto must be tcp or udp')
        port = entry.get('port')
        to_port = entry.get('to_port', port)
        for key, value in (('port', port), ('to_port', to_port)):
            if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= 65535:
                fail(f'{where}.{key} must be a port between 1 and 65535')
        if proto == 'tcp' and port == 22:
            fail(f'{where}: TCP 22 stays the SSH access to Dom0')
        if (proto, port) in {(f['proto'], f['port']) for f in forwards}:
            fail(f'{where}: {proto} {port} is already forwarded')
        ip, lan = vm_address(f'{where}.to', entry.get('to'))
        if ip in {x['ip'] for x in xoa}:
            fail(f'{where} must not publish XOA')
        forwards.append({'proto': proto, 'port': port, 'address': ip, 'to_port': to_port, 'lan': lan['name']})

    dns = raw.get('dns')
    if not isinstance(dns, list) or not dns:
        fail('router_dns_servers must list at least one resolver')
    dns = [str(address('router_dns_servers', server)) for server in dns]

    admin = None
    if raw.get('admin_vpn') is not None:
        settings = raw['admin_vpn']
        check_keys('admin_vpn', settings, ['address', 'endpoint', 'port', 'clients'])
        gw = interface('admin_vpn.address', settings.get('address'))
        if not gw.network.is_private:
            fail('admin_vpn.address must be private')
        endpoint = address('admin_vpn.endpoint', settings.get('endpoint'))
        if mode == 'dom0' and not public(endpoint):
            fail('admin_vpn.endpoint must be the public IPv4 address of the host')
        port = settings.get('port', ADMIN_PORT)
        if not isinstance(port, int) or isinstance(port, bool) or not 1024 <= port <= 65535 or port == SITES_PORT:
            fail(f'admin_vpn.port must be a port between 1024 and 65535 other than {SITES_PORT}')
        clients = settings.get('clients')
        if not isinstance(clients, dict):
            fail('admin_vpn.clients must map each person or device to its settings')
        parsed = []
        for name in sorted(clients):
            entry = clients[name]
            where = f'admin_vpn.clients.{name}'
            if not isinstance(name, str) or not CLIENT_NAME.match(name):
                fail(f'{where}: names use lowercase letters, digits and dashes')
            check_keys(where, entry, ['address', 'networks', 'admin', 'public_key'])
            client = interface(f'{where}.address', entry.get('address'), max_prefix=32)
            if client.network.prefixlen != 32 or not usable(gw.network, client.ip) or client.ip == gw.ip:
                fail(f'{where}.address must be a /32 inside {gw.network}, other than the gateway')
            key = entry.get('public_key')
            if key is not None and (not isinstance(key, str) or not WG_KEY.match(key)):
                fail(f'{where}.public_key must be a WireGuard public key')
            nets = entry.get('networks')
            if not isinstance(nets, list) or not all(isinstance(n, str) for n in nets):
                fail(f'{where}.networks must list the LANs this client may reach, such as [prod, peerhost/prod]')
            if len(set(nets)) != len(nets):
                fail(f'{where}.networks lists a network twice')
            parsed.append({
                'name': name,
                'address': str(client),
                'ip': str(client.ip),
                'networks': nets,
                'admin': boolean(f'{where}.admin', entry.get('admin'), False),
                'public_key': key,
            })
        for field in ('ip', 'public_key'):
            values = [c[field] for c in parsed if c[field]]
            if len(values) != len(set(values)):
                fail(f'admin_vpn.clients: each client needs its own {"address" if field == "ip" else "public key"}')
        admin = {
            'address': str(gw),
            'ip': str(gw.ip),
            'cidr': str(gw.network),
            'endpoint': str(endpoint),
            'port': port,
            'clients': parsed,
        }

    site = None
    if raw.get('site_vpn') is not None:
        settings = raw['site_vpn']
        check_keys('site_vpn', settings, ['address', 'endpoint', 'peer', 'networks'])
        tunnel = interface('site_vpn.address', settings.get('address'))
        if tunnel.network.prefixlen != 30:
            fail('site_vpn.address must be in a /30')
        endpoint = address('site_vpn.endpoint', settings.get('endpoint'))
        if mode == 'dom0' and not public(endpoint):
            fail('site_vpn.endpoint must be the public IPv4 address of the host')
        peer = settings.get('peer')
        if not isinstance(peer, str) or not peer or peer == host:
            fail('site_vpn.peer must name the other inventory host')
        exported = settings.get('networks', [])
        if not isinstance(exported, list) or any(n not in lans for n in exported):
            fail(f'site_vpn.networks must list LANs among {", ".join(lans)} shared with the peer')
        site = {
            'address': str(tunnel),
            'ip': str(tunnel.ip),
            'cidr': str(tunnel.network),
            'endpoint': str(endpoint),
            'peer': peer,
            'networks': sorted(set(exported)),
        }

    reserved = []
    if admin:
        reserved.append(('udp', admin['port']))
    if site:
        reserved.append(('udp', SITES_PORT))
    for f in forwards:
        if (f['proto'], f['port']) in reserved:
            fail(f'port_forwards: {f["proto"]} {f["port"]} is a WireGuard port of this host')

    return {
        'host': host,
        'mode': mode,
        'router_ip': str(up.ip),
        'uplink': {
            'network': network_name,
            'xcp_label': 'xcpng-uplink' if mode == 'dom0' else network_name,
            'address': str(up),
            'cidr': str(up.network),
            'gateway': str(gateway),
            'nat': nat,
        },
        # Dom0 on the transit network; empty for a routed uplink.
        'host_address': f'{gateway}/{up.network.prefixlen}' if mode == 'dom0' else '',
        'host_ip': str(gateway) if mode == 'dom0' else '',
        'lans': [lans[n] for n in sorted(lans)],
        'allow': [{'from': s, 'to': d} for s, d in flows],
        'port_forwards': forwards,
        'xoa': xoa,
        'admin': admin,
        'site': site,
        'ssh_sources': ssh_sources,
        'bastion': bastion,
        'dns': dns,
    }


def owned_networks(model):
    """Networks a host routes, named for overlap messages."""
    host = model['host']
    nets = [(f'{host}: router.networks.{lan["name"]}', lan['cidr']) for lan in model['lans']]
    if model['mode'] == 'dom0':
        nets.append((f'{host}: router.uplink', model['uplink']['cidr']))
    if model['admin']:
        nets.append((f'{host}: admin_vpn.address', model['admin']['cidr']))
    if model['site']:
        nets.append((f'{host}: site_vpn.address', model['site']['cidr']))
    return nets


def check_overlaps(nets):
    seen = []
    for name, cidr in nets:
        net = ipaddress.IPv4Network(cidr)
        for other_name, other in seen:
            if net.overlaps(other) and not (name.endswith('site_vpn.address') and other_name.endswith('site_vpn.address') and net == other):
                fail(f'{name} ({net}) overlaps {other_name} ({other})')
        seen.append((name, net))


def nft_set(values):
    values = list(values)
    return values[0] if len(values) == 1 else '{ ' + ', '.join(values) + ' }'


def combine(local, peer):
    """Derive routes, firewall rules and VPN destinations of the local host."""
    host = local['host']
    lans = {lan['name']: lan for lan in local['lans']}
    site = local['site']

    if site:
        if peer is None:
            fail(f'site_vpn.peer {site["peer"]} is not an inventory host')
        if not peer['site'] or peer['site']['peer'] != host:
            fail(f'{peer["host"]} must declare a site_vpn whose peer is {host}')
        if peer['site']['cidr'] != site['cidr'] or peer['site']['ip'] == site['ip']:
            fail('site_vpn.address of both members must be distinct addresses of the same /30')
        if peer['site']['endpoint'] == site['endpoint']:
            fail('site_vpn.endpoint of both members must differ')
        nets = owned_networks(local) + owned_networks(peer)
        check_overlaps([n for n in nets if not n[0].startswith(f'{peer["host"]}: site_vpn')])
    else:
        peer = None
        check_overlaps(owned_networks(local))
    peer_lans = {lan['name']: lan for lan in peer['lans']} if peer else {}
    dom0 = local['mode'] == 'dom0'
    peer_dom0 = bool(peer and peer['mode'] == 'dom0')

    def resolve(client, owner, owner_lans, other):
        """Return (local LAN names, remote LAN names) of a client of `owner`."""
        own, remote = [], []
        for entry in client['networks']:
            if '/' in entry:
                target, name = entry.split('/', 1)
                if not other or target != other['host'] or name not in {l['name'] for l in other['lans']}:
                    fail(f'{owner["host"]}: admin_vpn.clients.{client["name"]}.networks: {entry} is not a LAN of the intersite peer')
                remote.append(name)
            else:
                if entry not in owner_lans:
                    fail(f'{owner["host"]}: admin_vpn.clients.{client["name"]}.networks: {entry} is not one of its router.networks')
                own.append(entry)
        return own, remote

    # Peer networks reached through the tunnel (also the WireGuard AllowedIPs).
    peer_routes = []
    if peer:
        peer_routes = [lan['cidr'] for lan in peer['lans']]
        if peer['admin']:
            peer_routes.append(peer['admin']['cidr'])
        if peer_dom0:
            peer_routes.append(f'{peer["host_ip"]}/32')

    fw_input, fw_forward = [], []
    host_access, forwards = [], []

    for source in local['ssh_sources']:
        fw_input.append(f'iifname "uplink" ip saddr {source} tcp dport 22 accept')
    if local['admin']:
        fw_input.append(f'iifname "uplink" udp dport {local["admin"]["port"]} accept')
    if site:
        fw_input.append(f'iifname "uplink" udp dport {SITES_PORT} accept')

    for lan in local['lans']:
        fw_forward.append(f'iifname "{lan["ifname"]}" ip saddr != {lan["cidr"]} counter drop')
    fw_forward.append('ct state established,related accept')
    for lan in local['lans']:
        if not lan['internet']:
            continue
        if dom0:
            # Internet, but never Dom0 itself.
            fw_forward.append(f'iifname "{lan["ifname"]}" oifname "uplink" ip daddr != {local["uplink"]["cidr"]} accept')
        else:
            fw_forward.append(f'iifname "{lan["ifname"]}" oifname "uplink" accept')
    for flow in local['allow']:
        fw_forward.append(f'iifname "lan-{flow["from"]}" oifname "lan-{flow["to"]}" accept')
    for f in local['port_forwards']:
        fw_forward.append(f'iifname "uplink" oifname "lan-{f["lan"]}" ip daddr {f["address"]} {f["proto"]} dport {f["to_port"]} accept')
        entry = f'{f["proto"]}:{f["port"]}:{f["address"]}:{f["to_port"]}'
        if dom0 and peer_dom0 and (f['proto'], f['port']) == ('tcp', 443):
            # The peer Dom0 still reaches XAPI on the public address, which
            # cross-pool migrations use as the host's management address.
            entry += f':!{peer["site"]["endpoint"]}'
        forwards.append(entry)

    for xoa in local['xoa']:
        lan_if = lans[xoa['lan']]['ifname']
        if dom0:
            fw_forward.append(f'iifname "{lan_if}" oifname "uplink" ip saddr {xoa["ip"]} ip daddr {local["host_ip"]} tcp dport 443 accept')
            # Dom0 checks XOA and serves as SSH tunnel to its web UI.
            fw_forward.append(f'iifname "uplink" oifname "{lan_if}" ip saddr {local["host_ip"]} ip daddr {xoa["ip"]} tcp dport 443 accept')
            host_access.append(f'{xoa["ip"]}/32:tcp:443')
        if peer_dom0:
            fw_forward.append(f'iifname "{lan_if}" oifname "wg-sites" ip saddr {xoa["ip"]} ip daddr {peer["host_ip"]} tcp dport 443 accept')
    if peer and dom0:
        for xoa in peer['xoa']:
            fw_forward.append(f'iifname "wg-sites" oifname "uplink" ip saddr {xoa["ip"]} ip daddr {local["host_ip"]} tcp dport 443 accept')
            host_access.append(f'{xoa["ip"]}/32:tcp:443')

    if site:
        mine = [lans[n]['cidr'] for n in site['networks']]
        theirs = [peer_lans[n]['cidr'] for n in peer['site']['networks']]
        if mine and theirs:
            for name in site['networks']:
                ifname = lans[name]['ifname']
                fw_forward.append(f'iifname "{ifname}" oifname "wg-sites" ip daddr {nft_set(theirs)} accept')
                fw_forward.append(f'iifname "wg-sites" oifname "{ifname}" ip saddr {nft_set(theirs)} accept')
        forwards.append(f'udp:{SITES_PORT}:{local["router_ip"]}:{SITES_PORT}:{peer["site"]["endpoint"]}')

    clients = []
    if local['admin']:
        forwards.append(f'udp:{local["admin"]["port"]}:{local["router_ip"]}:{local["admin"]["port"]}')
        for client in local['admin']['clients']:
            own, remote = resolve(client, local, lans, peer)
            ip = client['ip']
            destinations = [f'{local["admin"]["ip"]}/32']
            for name in own:
                fw_forward.append(f'iifname "wg-admin" oifname "{lans[name]["ifname"]}" ip saddr {ip} ip daddr {lans[name]["cidr"]} accept')
                destinations.append(lans[name]['cidr'])
            for name in remote:
                fw_forward.append(f'iifname "wg-admin" oifname "wg-sites" ip saddr {ip} ip daddr {peer_lans[name]["cidr"]} accept')
                destinations.append(peer_lans[name]['cidr'])
            if client['admin']:
                fw_input.append(f'iifname "wg-admin" ip saddr {ip} tcp dport 22 accept')
                if dom0:
                    fw_forward.append(f'iifname "wg-admin" oifname "uplink" ip saddr {ip} ip daddr {local["host_ip"]} tcp dport {{ 22, 443 }} accept')
                    host_access.append(f'{ip}/32:tcp:22,443')
                    destinations.append(f'{local["host_ip"]}/32')
                if peer:
                    fw_forward.append(f'iifname "wg-admin" oifname "wg-sites" ip saddr {ip} ip daddr {peer["site"]["ip"]} tcp dport 22 accept')
                    destinations.append(f'{peer["site"]["ip"]}/32')
                if peer_dom0:
                    fw_forward.append(f'iifname "wg-admin" oifname "wg-sites" ip saddr {ip} ip daddr {peer["host_ip"]} tcp dport {{ 22, 443 }} accept')
                    destinations.append(f'{peer["host_ip"]}/32')
            clients.append(dict(client, destinations=destinations))

    if peer and peer['admin']:
        for client in peer['admin']['clients']:
            _, remote = resolve(client, peer, peer_lans, local)
            ip = client['ip']
            for name in remote:
                fw_forward.append(f'iifname "wg-sites" oifname "{lans[name]["ifname"]}" ip saddr {ip} ip daddr {lans[name]["cidr"]} accept')
            if client['admin']:
                fw_input.append(f'iifname "wg-sites" ip saddr {ip} tcp dport 22 accept')
                if dom0:
                    fw_forward.append(f'iifname "wg-sites" oifname "uplink" ip saddr {ip} ip daddr {local["host_ip"]} tcp dport {{ 22, 443 }} accept')
                    host_access.append(f'{ip}/32:tcp:22,443')

    internet = [lan['cidr'] for lan in local['lans'] if lan['internet']]
    fw_nat = []
    if not dom0 and local['uplink']['nat'] and internet:
        fw_nat.append(f'oifname "uplink" ip saddr {nft_set(internet)} masquerade')

    routes = [lan['cidr'] for lan in local['lans']]
    if local['admin']:
        routes.append(local['admin']['cidr'])
    routes += [r for r in peer_routes if not r.endswith('/32')]

    result = dict(local)
    result.update({
        'router_firewall': {'input': fw_input, 'forward': fw_forward, 'nat': fw_nat},
        'gateway': {
            # Dom0 masquerades the router itself and every LAN allowed online.
            'nat_sources': [f'{local["router_ip"]}/32'] + internet,
            'routes': routes,
            'forwards': forwards,
            'host_access': host_access,
        } if dom0 else None,
        'admin': dict(local['admin'], clients=clients) if local['admin'] else None,
        'site': dict(site, peer_endpoint=peer['site']['endpoint'], peer_ip=peer['site']['ip'],
                     allowed_ips=[f'{peer["site"]["ip"]}/32'] + peer_routes) if site else None,
    })
    return result


def main():
    data = json.loads(sys.argv[1])
    local = data['local']
    try:
        model = build(local)
    except ModelError as error:
        print(f'{local["host"]}: {error}', file=sys.stderr)
        sys.exit(1)
    peer = None
    if data.get('peer'):
        try:
            peer = build(data['peer'])
        except ModelError as error:
            print(f'{data["peer"]["host"]} (intersite peer): {error}', file=sys.stderr)
            sys.exit(1)
    try:
        print(json.dumps(combine(model, peer)))
    except ModelError as error:
        print(f'{local["host"]}: {error}', file=sys.stderr)
        sys.exit(1)


main()
