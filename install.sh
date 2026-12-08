#!/usr/bin/env bash
# tunnel-alert installer for Ubuntu / Debian.
#
#   curl -fsSL https://raw.githubusercontent.com/mehdi484/tunnel-alert-bot/main/install.sh | sudo bash
#
# Options:  --update        install the latest code, keep the config
#           --reconfigure   run the setup wizard again
#           --uninstall     remove everything (asks before deleting the config)
#
# Unattended install: set TA_NONINTERACTIVE=1 and TA_TOKEN, TA_CHAT_ID (plus optional
# TA_SERVER_NAME, TA_LANGUAGE, TA_API_BASE, TA_PROXY, TA_INTERVAL, TA_FAIL_THRESHOLD,
# TA_REMIND_EVERY, TA_PING_HOSTS, TA_SERVICES, TA_WG=all|none, TA_PPP=all|none,
# TA_DEVICE_HOSTS="10.0.0.2,router.example.com" TA_DEVICE_INTERVAL=10 TA_DEVICE_NAME=MikroTik).

set -euo pipefail

REPO="mehdi484/tunnel-alert-bot"
REF="${TA_REF:-main}"
RAW="${TA_RAW_BASE:-https://raw.githubusercontent.com/$REPO/$REF}"
APP_DIR=/opt/tunnel-alert
BIN=/usr/local/bin/tunnel-alert
CONF_DIR=/etc/tunnel-alert
CONF=$CONF_DIR/config.ini
STATE_DIR=/var/lib/tunnel-alert
UNIT=/etc/systemd/system/tunnel-alert.service

if [ -t 1 ]; then B=$'\e[1m'; G=$'\e[32m'; Y=$'\e[33m'; R=$'\e[31m'; C=$'\e[36m'; N=$'\e[0m'; else B='' G='' Y='' R='' C='' N=''; fi
info() { printf '%s\n' "${C}==>${N} $*"; }
ok()   { printf '%s\n' "${G}✓${N} $*"; }
warn() { printf '%s\n' "${Y}!${N} $*" >&2; }
die()  { printf '%s\n' "${R}✗ $*${N}" >&2; exit 1; }

INTERACTIVE=1
if [ "${TA_NONINTERACTIVE:-0}" = 1 ] || ! ( : </dev/tty ) 2>/dev/null; then INTERACTIVE=0; else exec 3</dev/tty; fi

# ask VAR "prompt" [default]
ask() {
  local __var=$1 prompt=$2 def=${3:-} ans=""
  if [ "$INTERACTIVE" = 1 ]; then
    if [ -n "$def" ]; then read -r -u 3 -p "$prompt [$def]: " ans || true
    else read -r -u 3 -p "$prompt: " ans || true; fi
  fi
  printf -v "$__var" '%s' "${ans:-$def}"
}

# yesno "prompt" Y|N  (returns 0 for yes)
yesno() {
  local def=$2 ans="" hint="y/N"
  [ "$def" = Y ] && hint="Y/n"
  if [ "$INTERACTIVE" = 1 ]; then read -r -u 3 -p "$1 [$hint]: " ans || true; fi
  ans=${ans:-$def}
  [[ $ans =~ ^[Yy] ]]
}

has_systemd() { [ -d /run/systemd/system ]; }

# ------------------------------------------------------------------ install files

install_deps() {
  local need=()
  command -v python3 >/dev/null || need+=(python3)
  command -v curl >/dev/null || need+=(curl)
  command -v ping >/dev/null || need+=(iputils-ping)
  [ -e /etc/ssl/certs/ca-certificates.crt ] || need+=(ca-certificates)
  [ ${#need[@]} -eq 0 ] && return
  command -v apt-get >/dev/null || die "please install: ${need[*]}"
  info "Installing ${need[*]}"
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -qq </dev/null >/dev/null || warn "apt-get update failed, trying anyway"
  apt-get install -y -qq "${need[@]}" </dev/null >/dev/null || die "apt-get install ${need[*]} failed"
  python3 -c 'import sys; sys.exit(sys.version_info < (3, 8))' || die "Python 3.8 or newer is needed"
}

install_files() {
  local src="${BASH_SOURCE[0]:-}" dir=""
  [ -n "$src" ] && [ -f "$src" ] && dir=$(cd "$(dirname "$src")" && pwd)
  mkdir -p "$APP_DIR" "$STATE_DIR"
  if [ -n "$dir" ] && [ -f "$dir/tunnel_alert.py" ] && [ "$dir" != "$APP_DIR" ]; then
    info "Installing from $dir"
    install -m 755 "$dir/tunnel_alert.py" "$APP_DIR/tunnel_alert.py"
    install -m 755 "$dir/install.sh" "$APP_DIR/install.sh"
  elif [ "$dir" = "$APP_DIR" ] && [ -f "$APP_DIR/tunnel_alert.py" ]; then
    :  # running the installed copy (reconfigure / uninstall)
  else
    info "Downloading from $RAW"
    local tmp; tmp=$(mktemp -d)
    curl -fsSL --retry 3 -m 60 "$RAW/tunnel_alert.py" -o "$tmp/tunnel_alert.py" ||
      die "Download failed. If GitHub is blocked here, download the repo zip elsewhere, copy it to the server and run: sudo bash install.sh"
    curl -fsSL --retry 3 -m 60 "$RAW/install.sh" -o "$tmp/install.sh" || die "Download failed"
    python3 -m py_compile "$tmp/tunnel_alert.py" || die "Downloaded file is broken"
    install -m 755 "$tmp/tunnel_alert.py" "$APP_DIR/tunnel_alert.py"
    install -m 755 "$tmp/install.sh" "$APP_DIR/install.sh"
    rm -rf "$tmp"
  fi
  printf '#!/bin/sh\nexec /usr/bin/env python3 %s/tunnel_alert.py "$@"\n' "$APP_DIR" >"$BIN"
  chmod 755 "$BIN"
  ok "Installed $("$BIN" version) to $APP_DIR"
}

install_service() {
  cat >"$UNIT" <<EOF
[Unit]
Description=tunnel-alert (Telegram alerts for tunnel and service outages)
After=network-online.target
Wants=network-online.target

[Service]
ExecStart=$BIN run --config $CONF
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
EOF
  if has_systemd; then
    systemctl daemon-reload
    systemctl enable tunnel-alert >/dev/null 2>&1
    systemctl restart tunnel-alert
    sleep 2
    if systemctl is-active --quiet tunnel-alert; then ok "Service tunnel-alert is running"
    else warn "Service did not start. See: journalctl -u tunnel-alert -n 50"; fi
  else
    warn "systemd not found; start the monitor yourself: $BIN run"
  fi
}

# ------------------------------------------------------------------ telegram helpers

tg_api() {  # tg_api METHOD [curl args...]
  local m=$1; shift
  curl -sS -m 20 ${PROXY:+-x "$PROXY"} "$API_BASE/bot$TOKEN/$m" "$@" 2>&1 || true
}

tg_getme() {
  BOT_USER=$(tg_api getMe | python3 -c 'import json,sys
try:
    j = json.load(sys.stdin)
    print(j["result"]["username"] if j.get("ok") else "")
except Exception:
    print("")' 2>/dev/null)
  [ -n "$BOT_USER" ]
}

# Prints "id<TAB>name" of the newest chat that messaged the bot.
tg_last_chat() {
  tg_api getUpdates -d timeout=0 | python3 -c 'import json,sys
try:
    j = json.load(sys.stdin)
except Exception:
    sys.exit()
for u in reversed(j.get("result") or []):
    c = (u.get("message") or u.get("channel_post") or {}).get("chat")
    if c:
        name = c.get("title") or " ".join(x for x in (c.get("first_name"), c.get("last_name")) if x) or c.get("username", "")
        print("%s\t%s" % (c["id"], name))
        break' 2>/dev/null
}

# ------------------------------------------------------------------ wizard

NAMES=() LABELS=() BODIES=() SILENT=()

slug() { printf '%s' "$1" | tr -cs 'A-Za-z0-9_.-' '-' | sed 's/^-*//; s/-*$//' | cut -c1-40; }

add_check() {  # add_check name label body
  local name base n=2
  base=$(slug "$1"); [ -n "$base" ] || base=check
  name=$base
  while printf '%s\n' "${NAMES[@]:-}" | grep -qx -- "$name"; do name="$base-$n"; n=$((n + 1)); done
  NAMES+=("$name"); LABELS+=("$2"); BODIES+=("$3"); SILENT+=(0)
  ok "Added check: $2"
}

wizard_telegram() {
  TOKEN=${TA_TOKEN:-${TOKEN:-}}
  CHAT_ID=${TA_CHAT_ID:-${CHAT_ID:-}}
  API_BASE=${TA_API_BASE:-${API_BASE:-https://api.telegram.org}}
  PROXY=${TA_PROXY:-${PROXY:-}}
  echo
  echo "${B}1. Telegram bot${N}"
  echo "   Create a bot with @BotFather in Telegram (/newbot) and copy its token."
  while :; do
    ask TOKEN "Bot token" "$TOKEN"
    if [ -z "$TOKEN" ]; then
      [ "$INTERACTIVE" = 1 ] || die "TA_TOKEN is required"
      continue
    fi
    if tg_getme; then ok "Bot: @$BOT_USER"; break; fi
    warn "Telegram rejected the token or is unreachable from this server ($API_BASE)."
    if [ "$INTERACTIVE" = 0 ]; then
      [ "${TA_SKIP_TELEGRAM_CHECK:-0}" = 1 ] && break
      die "Telegram check failed (set TA_SKIP_TELEGRAM_CHECK=1 to install anyway)"
    fi
    echo "   If Telegram is blocked here, use an HTTP proxy or a relay URL (see README)."
    if yesno "Set a proxy / relay and try again?" Y; then
      ask PROXY "HTTP proxy, e.g. http://1.2.3.4:8080 (empty for none)" "$PROXY"
      ask API_BASE "Telegram API URL or relay" "$API_BASE"
      continue
    fi
    yesno "Keep this token anyway?" N && break
  done

  if [ -z "$CHAT_ID" ] && [ "$INTERACTIVE" = 1 ]; then
    echo
    echo "   Now open ${B}@${BOT_USER:-your_bot}${N} in Telegram and send ${B}/start${N}"
    echo "   (or add the bot to a group or channel and send /start there)."
    local found="" i
    for i in $(seq 1 40); do
      found=$(tg_last_chat)
      [ -n "$found" ] && break
      printf '\r   Waiting for your message... %3ss ' $(( (40 - i) * 3 ))
      sleep 3
    done
    echo
    if [ -n "$found" ] && yesno "Send alerts to \"${found#*	}\" (id ${found%%	*})?" Y; then
      CHAT_ID=${found%%	*}
    fi
  fi
  while [ -z "$CHAT_ID" ]; do
    [ "$INTERACTIVE" = 1 ] || die "TA_CHAT_ID is required"
    ask CHAT_ID "Chat id (numbers; a group id starts with -100)" ""
  done
  local more=""
  ask more "Other chat ids that should get alerts, comma separated (optional)" ""
  if [ -n "$more" ]; then CHAT_ID="$CHAT_ID,$more"; fi
}

wizard_general() {
  echo
  echo "${B}2. General${N}"
  ask SERVER_NAME "Server name shown in alerts" "${TA_SERVER_NAME:-$(hostname)}"
  ask LANGUAGE "Alert language: fa (Persian) or en (English)" "${TA_LANGUAGE:-fa}"
  [[ $LANGUAGE == en ]] || LANGUAGE=fa
  ask INTERVAL "Seconds between checks" "${TA_INTERVAL:-30}"
  ask FAIL_THRESHOLD "Failed checks in a row before an alert" "${TA_FAIL_THRESHOLD:-3}"
  ask REMIND_HOURS "Repeat the alert every N hours while still down (0 = never)" "${TA_REMIND_HOURS:-1}"
  [[ $INTERVAL =~ ^[0-9]+$ ]] && [ "$INTERVAL" -ge 5 ] || INTERVAL=30
  [[ $FAIL_THRESHOLD =~ ^[0-9]+$ ]] && [ "$FAIL_THRESHOLD" -ge 1 ] || FAIL_THRESHOLD=3
  [[ $REMIND_HOURS =~ ^[0-9]+$ ]] || REMIND_HOURS=1
  REMIND_EVERY=${TA_REMIND_EVERY:-$((REMIND_HOURS * 3600))}
  COMMANDS=true
  echo "   Bot commands let you ask for /status and /mute alerts from Telegram."
  echo "   If this bot is already used on another server, answer N (only one server can read its commands)."
  yesno "Enable bot commands on this server?" Y || COMMANDS=false
}

detect_wireguard() {
  command -v wg >/dev/null || return 0
  local ifaces; ifaces=$(wg show interfaces 2>/dev/null || true)
  [ -n "$ifaces" ] || return 0
  local mode=${TA_WG:-ask}
  [ "$mode" = none ] && return 0
  local ifc line key ips lbl
  for ifc in $ifaces; do
    local peers=()
    mapfile -t peers < <(wg show "$ifc" allowed-ips 2>/dev/null)
    echo "   WireGuard ${B}$ifc${N} has ${#peers[@]} peer(s)."
    if [ ${#peers[@]} -gt 8 ] || { [ "$mode" = all ] && [ ${#peers[@]} -gt 1 ]; }; then
      if yesno "Alert when NO peer on $ifc has a recent handshake?" Y; then
        add_check "wg-$ifc" "WireGuard $ifc" $'type = wireguard\ninterface = '"$ifc"$'\nmax_age = 180'
      fi
      continue
    fi
    for line in "${peers[@]}"; do
      key=${line%%[[:space:]]*}
      ips=$(printf '%s' "${line#*[[:space:]]}" | tr -s '[:space:]' ' ')
      if yesno "Monitor WireGuard peer ${key:0:12}… (allowed ips: $ips)?" Y; then
        ask lbl "Name for this tunnel" "$ifc ${ips%% *}"
        add_check "wg-$ifc-${ips%%/*}" "$lbl" $'type = wireguard\ninterface = '"$ifc"$'\npeer = '"$key"$'\nmax_age = 180'
      fi
    done
  done
}

detect_services() {
  has_systemd || return 0
  local pattern='backpack|backhaul|rathole|gost|frp|chisel|udp2raw|kcptun|wg-quick|openvpn|ocserv|accel-ppp|strongswan|ipsec|xray|v2ray|x-ui|3x-ui|sing-box|hysteria|tuic|marzban|hiddify|haproxy|nginx|caddy|tunnel|vpn'
  local units u
  if [ -n "${TA_SERVICES:-}" ]; then
    for u in ${TA_SERVICES//,/ }; do add_check "svc-${u%.service}" "${u%.service}" "type = service"$'\n'"unit = $u"; done
    return 0
  fi
  [ "$INTERACTIVE" = 1 ] || return 0
  units=$(systemctl list-units --type=service --state=running --no-legend --plain 2>/dev/null |
          awk '{print $1}' | grep -E "$pattern" | grep -v '^tunnel-alert' || true)
  [ -n "$units" ] || return 0
  echo "   Running services that look like tunnels / proxies:"
  printf '%s\n' "$units" | sed 's/^/     /'
  local all=N
  yesno "Monitor all of them?" Y && all=Y
  for u in $units; do
    if [ "$all" = Y ] || yesno "Monitor $u?" N; then
      add_check "svc-${u%.service}" "${u%.service}" "type = service"$'\n'"unit = $u"
    fi
  done
}

need_pkg() {  # need_pkg COMMAND PACKAGE
  command -v "$1" >/dev/null && return 0
  command -v apt-get >/dev/null || { warn "Install $2 yourself for this check"; return 0; }
  info "Installing $2"
  DEBIAN_FRONTEND=noninteractive apt-get install -y -qq "$2" </dev/null >/dev/null 2>&1 || warn "apt-get install $2 failed"
}

detect_ppp() {
  command -v accel-cmd >/dev/null || return 0
  local rows line user ip type lbl mode=${TA_PPP:-ask}
  [ "$mode" = none ] && return 0
  rows=$(accel-cmd show sessions username,ip,type 2>/dev/null | awk -F'|' 'NR>2 {gsub(/ /,""); if ($1!="") print $1" "$2" "$3}' | sort -u -k1,1)
  [ -n "$rows" ] || return 0
  echo "   accel-ppp (SSTP / L2TP / PPTP / PPPoE) sessions connected now:"
  while read -r user ip type; do
    [ -n "$user" ] || continue
    if [ "$mode" = all ] || yesno "Monitor $type user $user ($ip)?" Y; then
      ask lbl "Name for it" "$type $user"
      add_check "ppp-$user" "$lbl" "type = ppp"$'\n'"username = $user"
    fi
  done <<<"$rows"
}

detect_openvpn() {
  local f cns cn lbl
  for f in /run/openvpn-server/status-*.log /run/openvpn/*status* /var/log/openvpn/*status* /etc/openvpn/*status*.log /etc/openvpn/server/*status*.log /var/log/openvpn-status.log; do
    [ -f "$f" ] || continue
    cns=$(python3 -c 'import sys
sys.path.insert(0, "'"$APP_DIR"'")
import tunnel_alert as t
print("\n".join(t.openvpn_clients(open(sys.argv[1], errors="replace").read())))' "$f" 2>/dev/null || true)
    [ -n "$cns" ] || continue
    echo "   OpenVPN clients connected now ($f):"
    while read -r cn; do
      [ -n "$cn" ] || continue
      if yesno "Monitor OpenVPN client $cn?" Y; then
        ask lbl "Name for it" "OpenVPN $cn"
        add_check "ovpn-$cn" "$lbl" "type = openvpn"$'\n'"common_name = $cn"$'\n'"status_file = $f"
      fi
    done <<<"$cns"
  done
}

detect_ipsec() {
  command -v swanctl >/dev/null || return 0
  local conns c lbl
  conns=$(swanctl --list-conns 2>/dev/null | awk -F: '/^[^ \t][^:]*: /{print $1}' | sort -u)
  [ -n "$conns" ] || return 0
  for c in $conns; do
    if yesno "Monitor IPsec connection $c?" Y; then
      ask lbl "Name for it" "IPsec $c"
      add_check "ipsec-$c" "$lbl" "type = ipsec"$'\n'"name = $c"
    fi
  done
}

detect_wifi() {
  local d ifc lbl
  for d in /sys/class/net/*/wireless; do
    [ -e "$d" ] || continue
    ifc=$(basename "$(dirname "$d")")
    if yesno "Monitor this server's Wi-Fi link $ifc?" Y; then
      need_pkg iw iw
      ask lbl "Name for it" "Wi-Fi $ifc"
      add_check "wifi-$ifc" "$lbl" "type = wifi"$'\n'"interface = $ifc"$'\n'"min_signal = -80"
    fi
  done
}

snmp_probe() {  # snmp_probe HOST COMMUNITY
  need_pkg snmpwalk snmp
  if snmpwalk -v2c -c "$2" -Oqv -t 2 -r 1 "$1" 1.3.6.1.2.1.1.5 >/dev/null 2>&1; then
    ok "SNMP answers on $1 ($(snmpwalk -v2c -c "$2" -Oqv -t 2 -r 1 "$1" 1.3.6.1.2.1.1.5 2>/dev/null | tr -d '"'))"
  else
    warn "No SNMP answer from $1. On MikroTik run:"
    warn "  /snmp set enabled=yes"
    warn "  /snmp community set [find default=yes] addresses=<this server's IP>/32"
    warn "On Ubiquiti: Services > SNMP Agent > enable. The check is added anyway."
  fi
}

menu_checks() {
  [ "$INTERACTIVE" = 1 ] || return 0
  local choice host port url unit name cmd lbl comm vendor sig user
  while :; do
    echo
    echo "   Add another check:"
    echo "     1) Ping a host or device (several addresses: OK while any answers)"
    echo "     2) TCP port (e.g. a relay server 1.2.3.4:443)"
    echo "     3) HTTP(S) URL"
    echo "     4) systemd service"
    echo "     5) SSTP / L2TP / PPTP / PPPoE connection (by user name or peer IP)"
    echo "     6) OpenVPN client (by common name)"
    echo "     7) IPsec connection"
    echo "     8) Radio link (MikroTik / Ubiquiti, over SNMP)"
    echo "     9) Interface on a router (MikroTik ether1, lte1, sstp-out1..., over SNMP)"
    echo "    10) This server's network interface (ppp0, tun0, gre1...)"
    echo "    11) This server's Wi-Fi"
    echo "    12) Custom command (exit code 0 = OK)"
    echo "     0) Done"
    ask choice "Choice" "0"
    case $choice in
      1) ask host "Host or IP (several, comma separated)" ""; [ -n "$host" ] || continue
         ask port "Every how many seconds" "$INTERVAL"
         [[ $port =~ ^[0-9]+$ ]] && [ "$port" -ge 2 ] || port=$INTERVAL
         ask lbl "Name" "ping $host"
         add_check "ping-$host" "$lbl" "type = ping"$'\n'"host = $host"$'\n'"count = 3"$'\n'"min_ok = 1"$'\n'"interval = $port" ;;
      2) ask host "Host or IP" ""; ask port "Port" ""; [ -n "$host" ] && [ -n "$port" ] || continue
         ask lbl "Name" "$host:$port"
         add_check "tcp-$host-$port" "$lbl" "type = tcp"$'\n'"host = $host"$'\n'"port = $port" ;;
      3) ask url "URL" "https://"; [ "${#url}" -gt 8 ] || continue
         ask lbl "Name" "$url"
         add_check "http-$url" "$lbl" "type = http"$'\n'"url = $url"$'\n'"expect_status = 200-399" ;;
      4) ask unit "Service name" ""; [ -n "$unit" ] || continue
         ask lbl "Name" "$unit"
         add_check "svc-$unit" "$lbl" "type = service"$'\n'"unit = $unit" ;;
      5) ask user "User name (accel-ppp), or empty to use the peer IP" ""
         if [ -n "$user" ]; then
           ask lbl "Name" "ppp $user"
           add_check "ppp-$user" "$lbl" "type = ppp"$'\n'"username = $user"
         else
           ask host "Peer IP of the ppp link" ""; [ -n "$host" ] || continue
           ask lbl "Name" "ppp $host"
           add_check "ppp-$host" "$lbl" "type = ppp"$'\n'"peer_ip = $host"
         fi ;;
      6) ask name "Common name" ""; [ -n "$name" ] || continue
         ask lbl "Name" "OpenVPN $name"
         add_check "ovpn-$name" "$lbl" "type = openvpn"$'\n'"common_name = $name" ;;
      7) ask name "Connection name (as in swanctl / ipsec.conf)" ""; [ -n "$name" ] || continue
         ask lbl "Name" "IPsec $name"
         add_check "ipsec-$name" "$lbl" "type = ipsec"$'\n'"name = $name" ;;
      8) ask host "Radio IP" ""; [ -n "$host" ] || continue
         ask vendor "Vendor: mikrotik or ubiquiti" "mikrotik"
         ask comm "SNMP community" "public"
         ask sig "Alert when the signal is weaker than (dBm)" "-80"
         ask lbl "Name" "radio $host"
         snmp_probe "$host" "$comm"
         add_check "radio-$host" "$lbl" "type = radio"$'\n'"host = $host"$'\n'"vendor = $vendor"$'\n'"community = $comm"$'\n'"min_signal = $sig"$'\n'"min_clients = 1" ;;
      9) ask host "Router IP" ""; ask name "Interface name on the router" ""; [ -n "$host" ] && [ -n "$name" ] || continue
         ask comm "SNMP community" "public"
         ask lbl "Name" "$name on $host"
         snmp_probe "$host" "$comm"
         add_check "snmpif-$host-$name" "$lbl" "type = snmp_interface"$'\n'"host = $host"$'\n'"community = $comm"$'\n'"interface = $name" ;;
      10) ask name "Interface" ""; [ -n "$name" ] || continue
         ask lbl "Name" "interface $name"
         add_check "if-$name" "$lbl" "type = interface"$'\n'"name = $name" ;;
      11) ask name "Wi-Fi interface" "wlan0"
         ask sig "Alert when the signal is weaker than (dBm)" "-80"
         need_pkg iw iw
         ask lbl "Name" "Wi-Fi $name"
         add_check "wifi-$name" "$lbl" "type = wifi"$'\n'"interface = $name"$'\n'"min_signal = $sig" ;;
      12) ask cmd "Command" ""; [ -n "$cmd" ] || continue
         ask lbl "Name" "custom"
         add_check "cmd-$lbl" "$lbl" "type = command"$'\n'"command = $cmd"$'\n'"timeout = 30" ;;
      *) break ;;
    esac
  done
}

menu_group() {
  [ "$INTERACTIVE" = 1 ] && [ ${#NAMES[@]} -ge 2 ] || return 0
  echo
  echo "   If two checks are a main path and its backup (e.g. a WireGuard tunnel and an"
  echo "   SSTP tunnel), you can get ONE alert only when both are down."
  yesno "Combine some checks like that?" N || return 0
  local i picks lbl members=() idx
  for i in "${!NAMES[@]}"; do echo "     $((i + 1))) ${LABELS[$i]}"; done
  ask picks "Numbers, comma separated" ""
  for idx in ${picks//,/ }; do
    [[ $idx =~ ^[0-9]+$ ]] && [ "$idx" -ge 1 ] && [ "$idx" -le ${#NAMES[@]} ] || continue
    members+=("${NAMES[$((idx - 1))]}"); SILENT[idx - 1]=1
  done
  [ ${#members[@]} -ge 2 ] || { warn "Need at least two checks; skipped."; return 0; }
  ask lbl "Name for the combined check" "all paths"
  local joined; joined=$(IFS=,; echo "${members[*]}")
  add_check "group-$lbl" "$lbl" "type = any"$'\n'"checks = ${joined//,/, }"
  ok "Those checks no longer alert on their own; \"$lbl\" alerts when all of them are down."
}

wizard_device() {
  local hosts=${TA_DEVICE_HOSTS:-} iv lbl
  echo "   ${B}Device check${N}: ping a device (e.g. your MikroTik) every few seconds, whatever"
  echo "   connection it uses. Give all its addresses (tunnel IPs, LAN IP, public IP or domain);"
  echo "   it counts as connected while ANY of them answers."
  if [ -z "$hosts" ]; then
    yesno "Add a device check?" Y || return 0
    ask hosts "Addresses, comma separated (e.g. 10.66.0.2, 10.67.0.3, router.example.com)" ""
  fi
  [ -n "$hosts" ] || return 0
  ask iv "Ping it every how many seconds" "${TA_DEVICE_INTERVAL:-10}"
  [[ $iv =~ ^[0-9]+$ ]] && [ "$iv" -ge 2 ] || iv=10
  ask lbl "Name" "${TA_DEVICE_NAME:-MikroTik}"
  add_check "device-$lbl" "$lbl" "type = ping"$'\n'"host = $hosts"$'\n'"count = 2"$'\n'"min_ok = 1"$'\n'"timeout = 1"$'\n'"interval = $iv"
  echo "   It alerts after $FAIL_THRESHOLD missed rounds, about $((iv * FAIL_THRESHOLD)) seconds."
}

wizard_checks() {
  echo
  echo "${B}3. What to watch${N}"
  wizard_device
  detect_wireguard
  detect_ppp
  detect_openvpn
  detect_ipsec
  detect_wifi
  detect_services
  local h hosts=${TA_PING_HOSTS:-}
  for h in ${hosts//,/ }; do add_check "ping-$h" "ping $h" "type = ping"$'\n'"host = $h"$'\n'"count = 3"$'\n'"min_ok = 1"; done
  menu_checks
  menu_group
  if [ ${#NAMES[@]} -eq 0 ]; then
    warn "No checks chosen; adding an internet check (ping 1.1.1.1). Change it later with: tunnel-alert edit"
    add_check internet "Internet" $'type = ping\nhost = 1.1.1.1\ncount = 3\nmin_ok = 1'
  fi
}

write_config() {
  mkdir -p "$CONF_DIR"
  if [ -f "$CONF" ]; then cp -p "$CONF" "$CONF.bak-$(date +%Y%m%d-%H%M%S)"; fi
  local i
  (
    umask 077
    {
      echo "; tunnel-alert config. Edit with: tunnel-alert edit   (all options: config.example.ini in the repo)"
      echo
      echo "[telegram]"
      echo "token = $TOKEN"
      echo "chat_id = $CHAT_ID"
      echo "api_base = $API_BASE"
      echo "proxy = $PROXY"
      echo "commands = $COMMANDS"
      echo
      echo "[general]"
      echo "server_name = $SERVER_NAME"
      echo "language = $LANGUAGE"
      echo "interval = $INTERVAL"
      echo "fail_threshold = $FAIL_THRESHOLD"
      echo "recover_threshold = 2"
      echo "remind_every = $REMIND_EVERY"
      echo "startup_message = true"
      for i in "${!NAMES[@]}"; do
        echo
        echo "[check:${NAMES[$i]}]"
        echo "label = ${LABELS[$i]}"
        printf '%s\n' "${BODIES[$i]}"
        if [ "${SILENT[$i]}" = 1 ]; then echo "silent = true"; fi
      done
    } >"$CONF"
  )
  chmod 600 "$CONF"
  "$BIN" --config "$CONF" validate >/dev/null || die "The generated config is invalid: $CONF"
  ok "Config written to $CONF"
}

# ------------------------------------------------------------------ commands

uninstall() {
  info "Removing tunnel-alert"
  if has_systemd; then systemctl disable --now tunnel-alert >/dev/null 2>&1 || true; fi
  rm -f "$UNIT" "$BIN"
  has_systemd && systemctl daemon-reload || true
  rm -rf "$APP_DIR" "$STATE_DIR"
  if [ -d "$CONF_DIR" ]; then
    if yesno "Also delete $CONF_DIR (it holds your bot token)?" N; then rm -rf "$CONF_DIR"; ok "Config deleted"
    else ok "Config kept in $CONF_DIR"; fi
  fi
  ok "Uninstalled"
}

main() {
  local mode=install
  case "${1:-}" in
    --uninstall) mode=uninstall ;;
    --reconfigure) mode=reconfigure ;;
    --update) mode=update ;;
    -h|--help) sed -n '2,13p' "${BASH_SOURCE[0]:-/dev/null}" 2>/dev/null || true; exit 0 ;;
    "") ;;
    *) die "unknown option $1" ;;
  esac
  [ "$(id -u)" = 0 ] || die "Run as root (sudo)."
  if [ "$mode" = uninstall ]; then uninstall; exit 0; fi

  echo "${B}tunnel-alert installer${N}: Telegram alerts when a tunnel or service goes down."
  if [ -r /etc/os-release ]; then
    # shellcheck disable=SC1091
    . /etc/os-release
    case "${ID:-}" in ubuntu|debian) ;; *) warn "Tested on Ubuntu/Debian; this is ${PRETTY_NAME:-unknown}." ;; esac
  fi
  install_deps
  install_files

  local configure=1
  if [ -f "$CONF" ] && [ "$mode" != reconfigure ]; then
    if [ "$mode" = update ] || ! yesno "A config already exists ($CONF). Run the setup wizard again?" N; then
      configure=0
      "$BIN" --config "$CONF" validate || die "Fix $CONF, then run the installer again."
    fi
  fi
  if [ "$configure" = 1 ]; then
    if has_systemd; then systemctl stop tunnel-alert >/dev/null 2>&1 || true; fi
    wizard_telegram
    wizard_general
    wizard_checks
    write_config
    echo
    info "Checking everything once:"
    "$BIN" --config "$CONF" check || true
    echo
    if "$BIN" --config "$CONF" test; then ok "Test message sent to Telegram"
    else warn "Could not send the test message now; alerts are queued and retried until Telegram is reachable."; fi
  fi
  install_service

  cat <<EOF

${G}${B}Done.${N} Useful commands:
  tunnel-alert check        run all checks now and print the result
  tunnel-alert test         send a test message
  tunnel-alert edit         edit $CONF and restart
  tunnel-alert logs         follow the log
  tunnel-alert reconfigure  run this wizard again
  tunnel-alert update       install the latest version
  tunnel-alert uninstall    remove it
In Telegram: /status  /check  /mute 60  /unmute
EOF
}

main "$@"
