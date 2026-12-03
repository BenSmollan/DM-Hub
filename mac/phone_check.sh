#!/bin/bash
# Checks why a phone can't open the DM Copilot phone-mic page. Run with DM Copilot open:
#   bash ~/DM-Hub/mac/phone_check.sh
# Prints a short report to copy back. Changes nothing.
cd "$(dirname "$0")/.." || exit 1
PORT="${DMC_PHONE_PORT:-8443}"
echo "== DM Copilot phone check =="
echo "version: $(git log -1 --format='%h %s' 2>/dev/null | cut -c1-70)"

echo
echo "-- this Mac's network addresses --"
for i in en0 en1 en2 en3; do a=$(ipconfig getifaddr $i 2>/dev/null); [ -n "$a" ] && echo "$i: $a"; done
ifconfig 2>/dev/null | awk '/^[a-z]/{n=($1 ~ /^(utun|ipsec|ppp)/)?$1:""} /inet /{ if (n!="") print "VPN-style " n " " $2 }' | head -5
echo "address the app picks: $(backend/.venv/bin/python -c 'import sys; sys.path.insert(0,"backend"); from app.phone import lan_candidates; print(", ".join(lan_candidates()))' 2>&1 | tail -1)"

echo
echo "-- is the phone page server running? --"
if lsof -nP -iTCP:$PORT -sTCP:LISTEN >/dev/null 2>&1; then
  lsof -nP -iTCP:$PORT -sTCP:LISTEN | awk 'NR>1{print "listening:", $1, $9}' | head -2
else
  echo "NOTHING is listening on port $PORT  <-- the phone part of the app isn't running"
fi
ENG=$(lsof -nP -iTCP:8765 -sTCP:LISTEN 2>/dev/null | awk 'NR==2{print $1" pid "$2}')
echo "main engine (8765): ${ENG:-not running}"

echo
echo "-- does it answer on the Wi-Fi address (from this Mac)? --"
for i in en0 en1; do
  a=$(ipconfig getifaddr $i 2>/dev/null); [ -z "$a" ] && continue
  r=$(curl -sk -m 5 -o /dev/null -w '%{http_code}' "https://$a:$PORT/ping")
  echo "https://$a:$PORT -> ${r:-no answer}  (200 = the page server answers)"
done

echo
echo "-- Mac firewall --"
FW=/usr/libexec/ApplicationFirewall/socketfilterfw
if [ -x $FW ]; then
  $FW --getglobalstate 2>/dev/null
  $FW --getstealthmode 2>/dev/null
  $FW --getblockall 2>/dev/null
  $FW --listapps 2>/dev/null | grep -iE -A1 "python|DM Copilot" | head -6
fi

echo
echo "-- VPN apps running --"
pgrep -il "nordvpn|proton|wireguard|openvpn|tailscale|cisco|globalprotect|forticlient" 2>/dev/null | head -5 || true

echo
echo "-- recent phone errors in the log --"
grep -iE "phone|8443|ssl|certificate" ~/Library/Logs/"DM Copilot.log" 2>/dev/null | tail -6
echo "== end =="
