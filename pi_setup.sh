#!/bin/bash
# ==============================================================================
# Basecamp -- Raspberry Pi 4 setup
#
#   git clone <repo-url> ~/basecamp
#   sudo bash ~/basecamp/pi_setup.sh [--no-hotspot | --offline]
#
# Target: Raspberry Pi OS Lite 64-bit, Bookworm or newer. Safe to run again.
#
# Run it with an Ethernet cable plugged in: after the reboot wlan0 is the access point for
# the ESP32 nodes and no longer connects to your WiFi. Without a cable the script stops,
# unless --no-hotspot leaves the WiFi alone or --offline says that is what you want: then
# you reach the Pi by joining its own network, at 192.168.4.1.
# ==============================================================================
set -euo pipefail

BASECAMP_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RUN_USER="${SUDO_USER:-}"
VENV="${BASECAMP_DIR}/venv"
ENV_FILE="${BASECAMP_DIR}/basecamp.env"

AP_SSID="Basecamp-Node"
AP_CHANNEL=6
AP_IP="192.168.4.1"
WIFI_COUNTRY="${WIFI_COUNTRY:-US}"

SERVICES=(logger presence audio csi sleepmode web)

HOTSPOT=1
OFFLINE=0
BOOT_CONFIG=""

step() { printf '\n\033[1;34m== %s\033[0m\n' "$1"; }
ok()   { printf '  \033[0;32m✓\033[0m %s\n' "$1"; }
warn() { printf '  \033[1;33m!\033[0m %s\n' "$1"; }
die()  { printf '\033[0;31mERROR: %s\033[0m\n' "$1" >&2; exit 1; }

as_user() { sudo -u "${RUN_USER}" "$@"; }

append_if_missing() {
    grep -qxF "$1" "$2" || { printf '%s\n' "$1" >> "$2"; ok "Added to $2: $1"; }
}

random_string() {   # length
    # || true: head closing the pipe makes tr fail, which pipefail would report
    LC_ALL=C tr -dc 'a-hjkmnp-z2-9' < /dev/urandom | head -c "$1" || true
}

env_value() {       # name -> value in basecamp.env, or nothing
    sed -n "s/^$1=//p" "${ENV_FILE}" | tail -n 1
}

# ── Checks ─────────────────────────────────────────────────────────────────────
check() {
    [ "$(id -u)" -eq 0 ] || die "Run with sudo: sudo bash pi_setup.sh"
    if [ -z "${RUN_USER}" ] || [ "${RUN_USER}" = root ]; then
        die "Run with sudo from the account that will own Basecamp, not from a root shell."
    fi
    grep -qi "raspberry pi" /proc/device-tree/model 2>/dev/null || die "This is not a Raspberry Pi."
    if [ -f /boot/firmware/config.txt ]; then
        BOOT_CONFIG=/boot/firmware/config.txt
    elif [ -f /boot/config.txt ]; then
        BOOT_CONFIG=/boot/config.txt
    else
        die "No config.txt in /boot/firmware or /boot."
    fi
    ok "$(tr -d '\0' < /proc/device-tree/model), user ${RUN_USER}, ${BASECAMP_DIR}"
}

# The hotspot takes the WiFi away, which would lock out somebody who is connected over it
wired() {
    local carrier net="${NET_DIR:-/sys/class/net}"
    for carrier in "${net}"/eth*/carrier "${net}"/en*/carrier "${net}"/usb*/carrier; do
        [ "$(cat "${carrier}" 2>/dev/null)" != 1 ] || return 0
    done
    return 1
}

check_network() {
    if [ "${HOTSPOT}" -eq 0 ] || [ "${OFFLINE}" -eq 1 ]; then return; fi
    wired || die "No Ethernet cable is connected. After this setup the Pi's WiFi is the network
  of the ESP32 nodes, and you could no longer reach the Pi over your own WiFi. Either
    - plug in an Ethernet cable and run this again, or
    - add --offline: you then join the network ${AP_SSID} and use ${AP_IP}, or
    - add --no-hotspot: the WiFi stays as it is, and there are no ESP32 nodes."
    ok "Ethernet is connected"
}

# ── Packages ───────────────────────────────────────────────────────────────────
packages() {
    apt-get update -qq
    # The Python hardware packages without an arm64 wheel are compiled: gcc, python3-dev
    apt-get install -y -qq python3-venv python3-dev gcc git \
        libportaudio2 ffmpeg fonts-dejavu-core i2c-tools util-linux-extra 2>/dev/null \
    || apt-get install -y -qq python3-venv python3-dev gcc git \
        libportaudio2 ffmpeg fonts-dejavu-core i2c-tools
    ok "System packages"
    [ -d "${VENV}" ] || as_user python3 -m venv "${VENV}"
    as_user "${VENV}/bin/pip" install -q --upgrade pip
    as_user "${VENV}/bin/pip" install -q -r "${BASECAMP_DIR}/requirements-pi.txt"
    ok "Python environment in ${VENV}"
}

# ── Settings ───────────────────────────────────────────────────────────────────
settings() {
    if [ ! -f "${ENV_FILE}" ]; then
        # Anybody who knows an ntfy topic can read it, so the name has to be unguessable
        cat > "${ENV_FILE}" << EOF
# Settings of this machine. Any name in server/config.py can be set here with
# BASECAMP_ in front. Not in git.
BASECAMP_MOCK_HARDWARE=false
BASECAMP_NTFY_TOPIC=basecamp-$(random_string 16)
BASECAMP_APP_BASE_URL=http://$(hostname).local:5000
BASECAMP_AP_PASSWORD=$(random_string 12)
BASECAMP_APP_PASSWORD=$(random_string 10)
EOF
        ok "Created ${ENV_FILE}"
    else
        ok "Kept ${ENV_FILE}"
    fi
    chown "${RUN_USER}:" "${ENV_FILE}"
    chmod 600 "${ENV_FILE}"
    as_user mkdir -p "${BASECAMP_DIR}/data/audio" "${BASECAMP_DIR}/logs"
    (cd "${BASECAMP_DIR}" && as_user "${VENV}/bin/python3" -c \
        "from server.config import DB_PATH; from server.db import init_db; init_db(DB_PATH)")
    ok "Database ready"
}

# ── Interfaces ─────────────────────────────────────────────────────────────────
interfaces() {
    # append_if_missing puts lines at the end of the file, where a [section] such as
    # [cm4] could swallow them; [all] resets that
    append_if_missing "[all]" "${BOOT_CONFIG}"
    append_if_missing "dtparam=i2c_arm=on" "${BOOT_CONFIG}"
    append_if_missing "dtparam=spi=on" "${BOOT_CONFIG}"
    append_if_missing "enable_uart=1" "${BOOT_CONFIG}"
    # The radar needs the full UART, which Bluetooth otherwise occupies
    append_if_missing "dtoverlay=disable-bt" "${BOOT_CONFIG}"
    # Presents the INMP441 on the I2S bus as a sound card
    append_if_missing "dtoverlay=googlevoicehat-soundcard" "${BOOT_CONFIG}"
    append_if_missing "dtoverlay=i2c-rtc,ds3231" "${BOOT_CONFIG}"
    # The Pi's own lights off: it stands beside a bed, in a white case
    local light
    for light in pwr_led_trigger=default-on pwr_led_activelow=off act_led_trigger=none \
                 act_led_activelow=off eth_led0=4 eth_led1=4; do
        append_if_missing "dtparam=${light}" "${BOOT_CONFIG}"
    done

    raspi-config nonint do_i2c 0
    raspi-config nonint do_spi 0
    raspi-config nonint do_serial_hw 0
    raspi-config nonint do_serial_cons 1       # 1 = no login prompt on the radar's port
    systemctl disable --now hciuart 2>/dev/null || true
    systemctl disable --now fake-hwclock 2>/dev/null || true   # would overwrite the RTC
    usermod -aG gpio,i2c,spi,dialout,audio "${RUN_USER}"
    ok "I2C, SPI, UART, I2S and RTC enabled from the next boot"
}

# Seen only once I2C is on, so the first run reports nothing
i2c_scan() {
    local scan addr name
    if ! scan="$(i2cdetect -y 1 2>/dev/null)"; then
        warn "The I2C bus appears after the reboot. Then check the wiring: i2cdetect -y 1"
        return
    fi
    while read -r addr name; do
        # UU: the kernel's RTC driver already holds that address
        if grep -qE "(^| )${addr}( |$)" <<< "${scan}" \
            || { [ "${addr}" = 68 ] && grep -q "UU" <<< "${scan}"; }; then
            ok "0x${addr} ${name}"
        else
            warn "0x${addr} ${name} not found, check the wiring"
        fi
    done << 'EOF'
23 BH1750 light
44 SHT40 temperature and humidity
59 SGP40 VOC
62 SCD40 CO2
68 DS3231 clock
EOF
}

# ── Hotspot for the ESP32 nodes ────────────────────────────────────────────────
hotspot() {
    apt-get install -y -qq hostapd dnsmasq
    raspi-config nonint do_wifi_country "${WIFI_COUNTRY}"
    rfkill unblock wlan 2>/dev/null || true

    local password
    password="$(env_value BASECAMP_AP_PASSWORD)"
    [ "${#password}" -ge 8 ] || die "BASECAMP_AP_PASSWORD in ${ENV_FILE} needs at least 8 characters."

    # hostapd owns wlan0; NetworkManager (Bookworm) or dhcpcd (older) keeps eth0
    if [ -d /etc/NetworkManager/conf.d ]; then
        printf '[keyfile]\nunmanaged-devices=interface-name:wlan0\n' \
            > /etc/NetworkManager/conf.d/basecamp.conf
    fi
    if [ -f /etc/dhcpcd.conf ]; then
        append_if_missing "denyinterfaces wlan0" /etc/dhcpcd.conf
    fi

    # 802.11n needs WMM and CCMP; without them the nodes fall back to 802.11g and CSI
    # has fewer subcarriers. One fixed 20 MHz channel keeps nights comparable.
    cat > /etc/hostapd/hostapd.conf << EOF
interface=wlan0
driver=nl80211
country_code=${WIFI_COUNTRY}
ssid=${AP_SSID}
hw_mode=g
channel=${AP_CHANNEL}
ieee80211n=1
wmm_enabled=1
auth_algs=1
wpa=2
wpa_key_mgmt=WPA-PSK
rsn_pairwise=CCMP
wpa_passphrase=${password}
EOF
    chmod 600 /etc/hostapd/hostapd.conf
    mkdir -p /etc/systemd/system/hostapd.service.d
    cat > /etc/systemd/system/hostapd.service.d/basecamp.conf << EOF
[Service]
ExecStartPost=/usr/sbin/ip address replace ${AP_IP}/24 dev wlan0
ExecStartPost=-/usr/sbin/iw dev wlan0 set power_save off
EOF

    # Addresses only: no DNS, no gateway and no forwarding, so the nodes stay isolated
    cat > /etc/dnsmasq.d/basecamp.conf << EOF
interface=wlan0
bind-dynamic
port=0
dhcp-range=${AP_IP%.*}.10,${AP_IP%.*}.50,255.255.255.0,24h
dhcp-option=option:router
EOF

    # Left behind by earlier versions of this script, which routed the nodes to the internet
    rm -f /etc/dnsmasq.d/basecamp-hotspot.conf /etc/sysctl.d/99-basecamp-forward.conf

    systemctl unmask hostapd
    systemctl enable hostapd dnsmasq
    ok "Access point ${AP_SSID} on channel ${AP_CHANNEL} from the next boot"
}

# ── Dashboard ──────────────────────────────────────────────────────────────────
dashboard() {
    if [ -f "${BASECAMP_DIR}/dashboard/dist/index.html" ]; then
        ok "Dashboard already built"
        return
    fi
    apt-get install -y -qq nodejs npm
    if (cd "${BASECAMP_DIR}/dashboard" && as_user npm ci --no-audit --no-fund \
            && as_user npm run build) > /tmp/basecamp-dashboard.log 2>&1; then
        ok "Dashboard built"
    else
        warn "The dashboard did not build (see /tmp/basecamp-dashboard.log). Build it on"
        warn "another computer with Node 20 and copy dashboard/dist here."
    fi
}

# ── Services ───────────────────────────────────────────────────────────────────
services() {
    local unit
    for unit in "${BASECAMP_DIR}"/systemd/basecamp-*; do
        sed -e "s|/home/pi/basecamp|${BASECAMP_DIR}|g" -e "s|^User=pi$|User=${RUN_USER}|" \
            "${unit}" > "/etc/systemd/system/$(basename "${unit}")"
    done
    rm -f "/etc/systemd/system/basecamp-notify@.service"     # replaced by ExecStopPost
    systemctl daemon-reload
    for unit in "${SERVICES[@]}"; do
        systemctl enable -q "basecamp-${unit}.service"
    done
    systemctl enable -q basecamp-backup.timer
    ok "Services start at the next boot: ${SERVICES[*]}"
}

summary() {
    cat << EOF

Setup is done. What is left:

  1. sudo reboot
  2. Subscribe to notifications in the ntfy app, topic:
       $(env_value BASECAMP_NTFY_TOPIC)
EOF
    [ "${HOTSPOT}" -eq 0 ] || cat << EOF
  3. Flash the ESP32 nodes (firmware/ESP32_SETUP.md) with this network:
       SSID ${AP_SSID}   password $(env_value BASECAMP_AP_PASSWORD)   target ${AP_IP}
EOF
    cat << EOF
  4. Check the hardware:    venv/bin/python3 server/selftest.py
     Check the services:    curl http://localhost:5000/health
  5. Calibrate CO2 at an open window:
                            sudo systemctl stop basecamp-logger
                            venv/bin/python3 server/calibrate_scd40.py
  6. Trust the VOC index only after 24 hours of running.

  Log form   http://$(hostname).local:5000
  Dashboard  http://$(hostname).local:5000/dashboard/
  Password   $(env_value BASECAMP_APP_PASSWORD) (any user name)
EOF
}

main() {
    case "${1:-}" in
        "") ;;
        --no-hotspot) HOTSPOT=0 ;;
        --offline) OFFLINE=1 ;;
        *) die "Unknown option $1. Usage: sudo bash pi_setup.sh [--no-hotspot | --offline]" ;;
    esac
    step "Checks";      check; check_network
    step "Packages";    packages
    step "Settings";    settings
    step "Interfaces";  interfaces; i2c_scan
    if [ "${HOTSPOT}" -eq 1 ]; then step "Hotspot"; hotspot; fi
    step "Dashboard";   dashboard
    step "Services";    services
    summary
}

# Lets the tests load the functions without running anything
if [ "${BASH_SOURCE[0]}" = "$0" ]; then main "$@"; fi
