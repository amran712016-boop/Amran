package main

import (
	"context"
	"encoding/binary"
	"errors"
	"math/rand/v2"
	"net"
	"net/netip"
	"os"
	"sync"
	"sync/atomic"
	"time"

	"golang.zx2c4.com/wireguard/tun"
	"gvisor.dev/gvisor/pkg/buffer"
	"gvisor.dev/gvisor/pkg/tcpip"
	"gvisor.dev/gvisor/pkg/tcpip/adapters/gonet"
	"gvisor.dev/gvisor/pkg/tcpip/header"
	"gvisor.dev/gvisor/pkg/tcpip/link/channel"
	"gvisor.dev/gvisor/pkg/tcpip/network/ipv4"
	"gvisor.dev/gvisor/pkg/tcpip/network/ipv6"
	"gvisor.dev/gvisor/pkg/tcpip/stack"
	"gvisor.dev/gvisor/pkg/tcpip/transport/tcp"
	"gvisor.dev/gvisor/pkg/tcpip/transport/udp"
)

// appPorts is the first of the ports that an app's connection may come from. Ours are below, a few for each.
const (
	appPorts = 32768
	ourPorts = 16384
	aFew     = 64
)

// shared is the interface of the apps with a second user: this app itself, which asks through the same tunnel now and
// then. Its packets go among theirs, and the answers to them are told from theirs by the connection they belong to.
type shared struct {
	tun.Device
	mine chan []byte
	mu   sync.RWMutex
	open map[flow]*channel.Endpoint
	any  atomic.Bool // whether open has any, so that the apps' packets are not even looked at when it has none

	silence silence
	turn    atomic.Uint32
}

func share(d tun.Device) *shared {
	s := &shared{Device: d, mine: make(chan []byte, 64), open: map[flow]*channel.Endpoint{}}
	s.turn.Store(rand.Uint32())
	s.silence.said = map[flow]words{}
	s.silence.again = func(packet []byte) bool {
		select {
		case s.mine <- packet:
			s.File().SetReadDeadline(time.Now())
			return true
		case <-time.After(time.Second): // it has been closed meanwhile
			return false
		}
	}
	return s
}

// flow is where a packet comes from and goes to.
type flow struct {
	protocol byte
	from, to netip.AddrPort
}

// flowOf is not ok for what is neither TCP nor UDP, and for a piece of a larger packet.
func flowOf(p []byte) (f flow, ok bool) {
	var from, to netip.Addr
	switch {
	case len(p) >= header.IPv4MinimumSize && p[0]>>4 == 4 && binary.BigEndian.Uint16(p[6:])&0x3fff == 0:
		f.protocol = p[9]
		from, to = netip.AddrFrom4([4]byte(p[12:16])), netip.AddrFrom4([4]byte(p[16:20]))
		p = p[min(len(p), int(p[0]&15)*4):]
	case len(p) >= header.IPv6MinimumSize && p[0]>>4 == 6:
		f.protocol = p[6]
		from, to = netip.AddrFrom16([16]byte(p[8:24])), netip.AddrFrom16([16]byte(p[24:40]))
		p = p[header.IPv6MinimumSize:]
	default:
		return
	}
	if len(p) < 4 || f.protocol != uint8(tcp.ProtocolNumber) && f.protocol != uint8(udp.ProtocolNumber) {
		return
	}
	f.from = netip.AddrPortFrom(from, binary.BigEndian.Uint16(p))
	f.to = netip.AddrPortFrom(to, binary.BigEndian.Uint16(p[2:]))
	return f, true
}

// Read gives WireGuard the next packet to send. It mostly waits for the apps', and send wakes it up for one of ours.
func (s *shared) Read(bufs [][]byte, sizes []int, offset int) (int, error) {
	for {
		select {
		case p := <-s.mine:
			sizes[0] = copy(bufs[0][offset:], p)
			s.silence.say(p, true)
			return 1, nil
		default:
		}
		n, err := s.Device.Read(bufs, sizes, offset)
		if !errors.Is(err, os.ErrDeadlineExceeded) {
			for i := range n {
				s.silence.say(bufs[i][offset:offset+sizes[i]], false)
			}
			return n, err
		}
		s.File().SetReadDeadline(time.Time{})
	}
}

// Write takes what has come out of the tunnel.
func (s *shared) Write(bufs [][]byte, offset int) (int, error) {
	for _, b := range bufs {
		s.silence.answer(b[offset:])
	}
	if s.any.Load() {
		theirs := make([][]byte, 0, len(bufs))
		for _, b := range bufs {
			if !s.take(b[offset:]) {
				theirs = append(theirs, b)
			}
		}
		if len(theirs) == 0 {
			return 0, nil
		}
		bufs = theirs
	}
	return s.Device.Write(bufs, offset)
}

func (s *shared) take(p []byte) bool {
	f, ok := flowOf(p)
	if !ok {
		return false
	}
	s.mu.RLock()
	link := s.open[f]
	s.mu.RUnlock()
	if link == nil {
		return false
	}
	protocol := header.IPv4ProtocolNumber
	if f.to.Addr().Is6() {
		protocol = header.IPv6ProtocolNumber
	}
	b := stack.NewPacketBuffer(stack.PacketBufferOptions{Payload: buffer.MakeWithData(p)})
	link.InjectInbound(protocol, b)
	b.DecRef()
	return true
}

// send puts what our own little stack sends among the apps' packets.
func (s *shared) send(ctx context.Context, link *channel.Endpoint) {
	for {
		p := link.ReadContext(ctx)
		if p == nil {
			return
		}
		var b []byte
		for _, x := range p.AsSlices() {
			b = append(b, x...)
		}
		p.DecRef()
		f, ok := flowOf(b)
		if !ok {
			continue
		}
		s.mu.Lock()
		s.open[flow{f.protocol, f.to, f.from}] = link
		s.any.Store(true)
		s.mu.Unlock()
		select {
		case s.mine <- b:
			s.File().SetReadDeadline(time.Now())
		default: // lost, as any packet may be
		}
	}
}

func (s *shared) forget(link *channel.Endpoint) {
	s.mu.Lock()
	defer s.mu.Unlock()
	for f, l := range s.open {
		if l == link {
			delete(s.open, f)
		}
	}
	s.any.Store(len(s.open) > 0)
}

// own is a connection of this app itself through the tunnel, and the little stack it was made with.
type own struct {
	*gonet.TCPConn
	end func()
}

func (o own) Close() error {
	err := o.TCPConn.Close()
	time.AfterFunc(time.Second, o.end) // the other side is still told
	return err
}

// reach connects from one of the tunnel's own addresses, with a network stack that lives as long as the connection.
func (s *shared) reach(ctx context.Context, addresses []netip.Addr, dns []netip.AddrPort, mtu int, to string) (net.Conn, error) {
	st := stack.New(stack.Options{
		NetworkProtocols:   []stack.NetworkProtocolFactory{ipv4.NewProtocol, ipv6.NewProtocol},
		TransportProtocols: []stack.TransportProtocolFactory{tcp.NewProtocol, udp.NewProtocol},
	})
	link := channel.New(256, uint32(mtu), "")
	running, stop := context.WithCancel(context.Background())
	var once sync.Once
	end := func() {
		once.Do(func() {
			stop()
			s.forget(link)
			link.Close()
			st.Close()
		})
	}
	// Android gives the apps ports from 32768 on, and knows nothing of ours. A connection of theirs that differed from one of
	// ours in nothing would be taken for it, here and by the place it leads to. That place also remembers a port for a minute
	// or more after its last use, and may leave the next connection from there without an answer: so each gets others.
	first := uint16(ourPorts + s.turn.Add(1)%((appPorts-ourPorts)/aFew)*aFew)
	if e := st.SetPortRange(first, first+aFew-1); e != nil {
		end()
		return nil, errors.New(e.String())
	}
	if e := st.CreateNIC(nic, link); e != nil {
		end()
		return nil, errors.New(e.String())
	}
	protocol := func(a netip.Addr) tcpip.NetworkProtocolNumber {
		if a.Is4() {
			return ipv4.ProtocolNumber
		}
		return ipv6.ProtocolNumber
	}
	kind := "ip6"
	for _, a := range addresses {
		if a.Is4() {
			kind = "ip4"
		}
		if e := st.AddProtocolAddress(nic, tcpip.ProtocolAddress{Protocol: protocol(a), AddressWithPrefix: tcpip.AddrFromSlice(a.AsSlice()).WithPrefix()},
			stack.AddressProperties{}); e != nil {
			end()
			return nil, errors.New(e.String())
		}
	}
	st.SetRouteTable([]tcpip.Route{{Destination: header.IPv4EmptySubnet, NIC: nic}, {Destination: header.IPv6EmptySubnet, NIC: nic}})
	go s.send(running, link)
	c, err := dialer(func(ctx context.Context, network string, to netip.AddrPort) (net.Conn, error) {
		a := tcpip.FullAddress{NIC: nic, Addr: tcpip.AddrFromSlice(to.Addr().AsSlice()), Port: to.Port()}
		if network == "udp" {
			return gonet.DialUDP(st, nil, &a, protocol(to.Addr()))
		}
		return gonet.DialContextTCP(ctx, st, a, protocol(to.Addr()))
	}).reach(ctx, kind, dns, to)
	if err != nil {
		end()
		return nil, err
	}
	return own{c.(*gonet.TCPConn), end}, nil
}
