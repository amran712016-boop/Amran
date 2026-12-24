#!/bin/bash
# A real WireGuard server on this Linux machine for trial.py. An emulator reaches it at 10.0.2.2.
#   server.sh up <file to write for the phone>     server.sh off     server.sh on
set -eu
d=wg-trial
case $1 in
up)
    sudo modprobe wireguard || true
    server=$(wg genkey) phone=$(wg genkey)
    sudo ip link add $d type wireguard
    key=/etc/wireguard/$d.key                              # (the only folder Ubuntu lets wg read)
    echo "$server" | sudo sh -c "umask 077; cat > $key"
    sudo wg set $d listen-port 51820 private-key $key peer "$(echo "$phone" | wg pubkey)" allowed-ips 10.66.66.2/32
    sudo rm $key
    sudo ip address add 10.66.66.1/24 dev $d
    sudo ip link set $d up mtu 1420
    sudo sysctl -qw net.ipv4.ip_forward=1
    sudo iptables -t nat -A POSTROUTING -s 10.66.66.0/24 ! -o $d -j MASQUERADE
    sudo iptables -I FORWARD -i $d -j ACCEPT
    sudo iptables -I FORWARD -o $d -j ACCEPT
    # a site that answers with its visitor's address
    nohup python3 -c '
import http.server
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(s):
        b = s.client_address[0].encode()
        s.send_response(200); s.send_header("Content-Length", str(len(b))); s.end_headers(); s.wfile.write(b)
http.server.ThreadingHTTPServer(("0.0.0.0", 8080), H).serve_forever()' > /dev/null 2>&1 &
    cat > "$2" <<C
# who http://10.66.66.1:8080/
[Interface]
PrivateKey = $phone
Address = 10.66.66.2/32
DNS = 1.1.1.1

[Peer]
PublicKey = $(echo "$server" | wg pubkey)
Endpoint = 10.0.2.2:51820
AllowedIPs = 0.0.0.0/0, ::/0
C
    ;;
off) sudo ip link set $d down ;;
on) sudo ip link set $d up ;;
esac
