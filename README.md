# tunnel-alert

Telegram alerts when a tunnel, server or service goes down, and again when it comes back.
One script installs it on Ubuntu or Debian; a setup wizard asks for the bot and finds what to watch.

[فارسی](README.fa.md)

```bash
curl -fsSL https://raw.githubusercontent.com/mehdi484/tunnel-alert-bot/main/install.sh | sudo bash
```

```
🔴 Router tunnel is DOWN
🖥 vps-frankfurt
📝 wg0: last handshake 412s ago
🕒 2026-12-08 14:02:11

🟢 Router tunnel is back UP
🖥 vps-frankfurt
⏱ Downtime: 7 min 40 s
```

## What it can watch

| Type | Healthy when |
|---|---|
| `wireguard` | a peer (or any peer) on the interface did a handshake in the last `max_age` seconds |
| `ppp` | an SSTP, L2TP, PPTP or PPPoE session is up: by user name (accel-ppp) or by peer IP (pppd, xl2tpd, sstpc…) |
| `openvpn` | a client (common name) is in the OpenVPN status file, and the file is fresh |
| `ipsec` | an IPsec connection is established (strongSwan `swanctl` or `ipsec status`) |
| `radio` | a radio link (MikroTik or Ubiquiti airMAX, over SNMP) answers, is linked, and the signal is at least `min_signal` dBm |
| `snmp_interface` | an interface on a router is up, over SNMP: MikroTik `ether1`, `lte1`, `sstp-out1`, `pppoe-out1`, `wlan1`… |
| `wifi` | this server's own Wi-Fi is connected with a good signal (or, in `ap` mode, has clients) |
| `ping` | at least `min_ok` of `count` pings come back. Give several addresses (`host = 10.66.0.2, 10.67.0.3, router.example.com`) to watch a **device** whatever connection it uses: it is up while any of them answers |
| `tcp` | a TCP port accepts connections (relay servers, SSH, panels) |
| `http` | a URL answers with the expected status, optionally containing some text |
| `service` | a systemd service is `active` (BackPack, Xray, x-ui, OpenVPN, accel-ppp…) |
| `interface` | a network interface exists and is up (`ppp0`, `tun0`, `gre1`…) |
| `command` | any shell command exits with 0 |
| `any` / `all` | a group: one alert only when all members are down (main path + backup) |

The wizard finds these by itself and asks which ones to watch: WireGuard peers, connected
accel-ppp users (SSTP / L2TP / PPTP / PPPoE), OpenVPN clients, IPsec connections, the
server's Wi-Fi, and running tunnel/proxy services.

### Radios and routers (SNMP)

`radio` and `snmp_interface` read the device over SNMP, so turn SNMP on there first:

```
# MikroTik
/snmp set enabled=yes
/snmp community set [find default=yes] addresses=SERVER_IP/32
# Ubiquiti airMAX: Services > SNMP Agent > Enable
```

A radio counts as down when it stops answering, has no wireless link, or its signal drops
below `min_signal`. MikroTik support covers the classic `wireless` package (RouterOS 6, and 7 with
`wireless`); for the newer `wifi` package watch the interface with `snmp_interface` instead. Other vendors
work with `vendor = custom` and a `signal_oid`. The installer adds the `snmp` package when needed.

## Features

- **Device check, independent of connections:** ping a device such as a MikroTik on all its
  addresses every few seconds. The wizard offers it first. Every check can have its own
  `interval` (e.g. the router every 5 s, the rest every 30 s).
- Alerts on state changes only, after `fail_threshold` failures in a row (no flapping spam),
  with the downtime in the recovery message and an optional reminder while still down.
- If Telegram is unreachable (common on servers in Iran), alerts are queued and sent when
  it is back, marked with how late they are. Supports an HTTP proxy or a relay URL.
- Bot commands: `/status`, `/check`, `/mute 60`, `/unmute`, `/id`. Only the chats in the
  config get answers.
- Persian or English messages.
- Survives restarts: an outage that started before a reboot is still reported when it ends.
- Python 3 standard library only, nothing else to install. Runs as a systemd service.

## Install

You need a bot token from [@BotFather](https://t.me/BotFather) (`/newbot`). Run the
one-liner above as root and answer the questions. The wizard:

1. checks the token, then waits for you to send `/start` to the bot and picks up your chat id
   (works for groups and channels too);
2. asks for the server name, language, check interval and reminders;
3. offers the WireGuard peers and tunnel services it found, then lets you add ping, TCP,
   HTTP, service, interface and command checks, and combine a main path with its backup;
4. runs every check once, sends a test message and starts the service.

### GitHub is blocked on the server

Download the repo as a zip on another machine, copy it to the server, then:

```bash
unzip tunnel-alert-bot-main.zip && cd tunnel-alert-bot-main && sudo bash install.sh
```

### Telegram is blocked on the server

Either set `proxy = http://host:port` in the config, or deploy the tiny
[Cloudflare Worker](docs/cloudflare-worker.js) and set `api_base` to its URL.
The wizard asks for both when the token check fails.

### Unattended install

```bash
curl -fsSL https://raw.githubusercontent.com/mehdi484/tunnel-alert-bot/main/install.sh -o install.sh
sudo TA_NONINTERACTIVE=1 TA_TOKEN=123:abc TA_CHAT_ID=123456 TA_SERVER_NAME=relay-1 \
     TA_LANGUAGE=en TA_PING_HOSTS=10.0.0.1,1.1.1.1 TA_SERVICES=xray,nginx TA_WG=all bash install.sh
```

Other variables: `TA_API_BASE`, `TA_PROXY`, `TA_INTERVAL`, `TA_FAIL_THRESHOLD`,
`TA_REMIND_EVERY` (seconds), `TA_WG=none`, `TA_SKIP_TELEGRAM_CHECK=1`.

## Use

```
tunnel-alert check        run all checks now and print the result
tunnel-alert test         send a test message
tunnel-alert edit         edit the config, validate it and restart
tunnel-alert logs         follow the log
tunnel-alert chat-id      list chats that messaged the bot
tunnel-alert reconfigure  run the wizard again
tunnel-alert update       install the latest version (keeps the config)
tunnel-alert uninstall    remove it
```

The config lives in `/etc/tunnel-alert/config.ini` (mode 600, it holds the token).
Every option is explained in [config.example.ini](config.example.ini).

### One bot, many servers

Use the same token everywhere and give each server its own `server_name`. Only one
server can read bot commands, so set `commands = false` on the others (the wizard asks).
Alerts work on all of them.

## Uninstall

```bash
sudo tunnel-alert uninstall
```

It asks before deleting `/etc/tunnel-alert`.

## License

MIT
