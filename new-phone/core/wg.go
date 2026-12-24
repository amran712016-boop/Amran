package main

import (
	"fmt"
	"strconv"
	"strings"

	"golang.org/x/sys/unix"
	"golang.zx2c4.com/wireguard/conn"
	"golang.zx2c4.com/wireguard/device"
	"golang.zx2c4.com/wireguard/tun"
)

// wireguard carries the traffic of the new phone's apps to a WireGuard server, whose address the internet then sees.
type wireguard struct {
	dev *device.Device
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
}

func (o *outside) Open(port uint16) ([]conn.ReceiveFunc, uint16, error) {
	receive, port, err := o.Bind.Open(port)
	if err == nil {
		o.each(o.protect)
	}
	return receive, port, err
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
// protect is only called before startWireGuard returns.
func startWireGuard(fd int, settings string, protect func(fd int)) (*wireguard, error) {
	t, _, err := tun.CreateUnmonitoredTUNFromFD(fd)
	if err != nil {
		unix.Close(fd)
		return nil, err
	}
	dev := device.NewDevice(t, &outside{conn.NewStdNetBind(), protect}, &device.Logger{Verbosef: device.DiscardLogf, Errorf: logf})
	if err = dev.IpcSet(settings); err == nil {
		dev.DisableSomeRoamingForBrokenMobileSemantics()
		err = dev.Up()
	}
	if err != nil {
		dev.Close()
		return nil, err
	}
	return &wireguard{dev}, nil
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
	close()
}
