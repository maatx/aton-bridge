# Router examples (DNAT)

Replace the placeholders with **your own** values:

| Placeholder | Meaning |
|---|---|
| `INVERTER_IP` | LAN IP of the inverter (give it a DHCP reservation) |
| `ATON_SERVER_IP` | IP of the ATON server the inverter connects to (README, Step 1) |
| `BRIDGE_IP` | LAN IP of the machine running aton-bridge (give it a fixed IP too) |

All examples redirect **only** TCP traffic **from the inverter** to the ATON server on port 55567.
Never omit the source restriction: the bridge itself connects to the same server and port.

## UniFi (Network 9.x / 10.x / 11.x)

1. Settings → Policy Engine (or Routing) → **NAT** → Create → type **DNAT**.
2. Interface: the network/VLAN where the inverter is.
3. Translated IP: `BRIDGE_IP`, translated port: `55567`, protocol **TCP**, IPv4.
4. Source: IP `INVERTER_IP`, any port.
5. Destination: IP `ATON_SERVER_IP`, port `55567`.
6. If the inverter's network is isolated from the bridge's network, add a firewall policy:
   **Allow**, source `INVERTER_IP`, destination `BRIDGE_IP` port **TCP 55567**, placed **above** the blocking policy.

Menu names vary between versions.

## Linux router with iptables

```bash
iptables -t nat -A PREROUTING -s INVERTER_IP -d ATON_SERVER_IP -p tcp --dport 55567 \
  -j DNAT --to-destination BRIDGE_IP:55567
# only if your FORWARD policy is restrictive:
iptables -A FORWARD -s INVERTER_IP -d BRIDGE_IP -p tcp --dport 55567 -j ACCEPT
```

## OpenWrt (/etc/config/firewall), example to adapt

```
config redirect
	option name 'aton-bridge'
	option target 'DNAT'
	option src 'lan'
	option dest 'lan'
	option proto 'tcp'
	option src_ip 'INVERTER_IP'
	option src_dip 'ATON_SERVER_IP'
	option src_dport '55567'
	option dest_ip 'BRIDGE_IP'
	option dest_port '55567'
```

Adjust `src`/`dest` zones to your setup, then `service firewall restart`.

## Forcing the inverter onto the new rule

DNAT only applies to **new** connections. On Linux-based routers (UniFi included, via SSH):

```bash
conntrack -D -s INVERTER_IP -d ATON_SERVER_IP
```

The inverter then reconnects by itself (observed: from a few seconds to about 6 minutes).
Rebooting the router or the inverter's network module also works.

## Rollback

Disable the DNAT rule and force a new connection the same way. The inverter goes back to talking
to the ATON cloud directly.
