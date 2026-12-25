package main

import (
	"context"
	"fmt"
	"net"
	"net/netip"
	"strconv"
	"strings"

	"golang.org/x/sys/unix"
	"golang.zx2c4.com/wireguard/conn"
	"golang.zx2c4.com/wireguard/device"
	"golang.zx2c4.com/wireguard/tun"
)

// wireguard carries the traffic of the new phone's apps to a WireGuard server, whose address the internet then sees.
type wireguard struct {
	dev       *device.Device
	apps      *shared
	addresses []netip.Addr
	dns       []netip.AddrPort
	mtu       int
}

// sockets is what WireGuard's sockets offer on Android only, for the reason they are needed here.
type sockets interface {
	PeekLookAtSocketFd4() (int, error)
	PeekLookAtSocketFd6() (int, error)
}

// outside is WireGuard's own sockets, each kept out of the tunnel it carries before anything is sent through it.
type outside struct {
	conn.Bind
	protect func(fd int)
	heard   func(handshake bool) // something has come
}

func (o *outside) Open(port uint16) ([]conn.ReceiveFunc, uint16, error) {
	all, port, err := o.Bind.Open(port)
	if err == nil {
		o.each(o.protect)
	}
	for i, receive := range all {
		all[i] = func(packets [][]byte, sizes []int, from []conn.Endpoint) (int, error) {
			n, err := receive(packets, sizes, from)
			if err == nil && n > 0 {
				handshake := false
				for k := range n {
					handshake = handshake || sizes[k] > 0 && (packets[k][0] == device.MessageInitiationType || packets[k][0] == device.MessageResponseType)
				}
				o.heard(handshake)
			}
			return n, err
		}
	}
	return all, port, err
}

func (o *outside) each(do func(fd int)) {
	b, ok := o.Bind.(sockets)
	if !ok {
		return
	}
	for _, look := range []func() (int, error){b.PeekLookAtSocketFd4, b.PeekLookAtSocketFd6} {
		func() {
			defer func() { recover() }() // a phone without IPv6 has no such socket
			if fd, err := look(); err == nil {
				do(fd)
			}
		}()
	}
}

// startWireGuard takes over fd. settings are in WireGuard's own "uapi" form; addresses in them are already resolved.
// addresses, dns and mtu are those of the interface. protect is only called before startWireGuard returns.
func startWireGuard(fd, mtu int, addresses, dns, settings string, protect func(fd int)) (*wireguard, error) {
	t, _, err := tun.CreateUnmonitoredTUNFromFD(fd)
	if err != nil {
		unix.Close(fd)
		return nil, err
	}
	apps := share(t)
	dev := device.NewDevice(apps, &outside{conn.NewStdNetBind(), protect, apps.silence.hear}, &device.Logger{Verbosef: device.DiscardLogf, Errorf: logf})
	if err = dev.IpcSet(settings); err == nil {
		apps.silence.renew = func() { renew(dev, settings) }
		dev.DisableSomeRoamingForBrokenMobileSemantics()
		err = dev.Up()
	}
	if err != nil {
		dev.Close()
		return nil, err
	}
	w := &wireguard{dev: dev, apps: apps, dns: servers(dns), mtu: mtu}
	for _, a := range strings.Fields(addresses) {
		if p, err := netip.ParsePrefix(a); err == nil {
			w.addresses = append(w.addresses, p.Addr())
		}
	}
	return w, nil
}

// renew has the next packet to each server wait for a new handshake.
func renew(dev *device.Device, settings string) {
	for _, line := range strings.Split(settings, "\n") {
		var k device.NoisePublicKey
		if key, ok := strings.CutPrefix(line, "public_key="); ok && k.FromHex(key) == nil {
			if server := dev.LookupPeer(k); server != nil {
				server.ExpireCurrentKeypairs()
			}
		}
	}
}

// servers reads addresses with spaces between them, as DNS servers.
func servers(text string) (all []netip.AddrPort) {
	for _, s := range strings.Fields(text) {
		if a, err := netip.ParseAddr(s); err == nil {
			all = append(all, netip.AddrPortFrom(a, 53))
		}
	}
	return
}

func (w *wireguard) reach(ctx context.Context, to string) (net.Conn, error) {
	return w.apps.reach(ctx, w.addresses, w.dns, w.mtu, to)
}

// stats is "last handshake (unix seconds, 0 for never), bytes sent, bytes received".
func (w *wireguard) stats() string {
	var shake, sent, received uint64
	text, err := w.dev.IpcGet()
	if err != nil {
		return "0 0 0"
	}
	for _, line := range strings.Split(text, "\n") {
		key, value, _ := strings.Cut(line, "=")
		n, _ := strconv.ParseUint(value, 10, 64)
		switch key {
		case "last_handshake_time_sec":
			shake = max(shake, n)
		case "tx_bytes":
			sent += n
		case "rx_bytes":
			received += n
		}
	}
	return fmt.Sprint(shake, " ", sent, " ", received)
}

func (w *wireguard) close() { w.dev.Close() }

func (m *sim) stats() string {
	return fmt.Sprint(0, " ", m.sent.Load(), " ", m.received.Load())
}

type tunnel interface {
	stats() string
	// reach connects to an address outside through this tunnel, as the apps' own connections do.
	reach(ctx context.Context, to string) (net.Conn, error)
	close()
}
