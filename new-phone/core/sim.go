package main

import (
	"context"
	"encoding/binary"
	"errors"
	"net"
	"net/netip"
	"os"
	"sync"
	"sync/atomic"
	"syscall"
	"time"

	"golang.org/x/sys/unix"
	"gvisor.dev/gvisor/pkg/buffer"
	"gvisor.dev/gvisor/pkg/tcpip"
	"gvisor.dev/gvisor/pkg/tcpip/adapters/gonet"
	"gvisor.dev/gvisor/pkg/tcpip/header"
	"gvisor.dev/gvisor/pkg/tcpip/link/channel"
	"gvisor.dev/gvisor/pkg/tcpip/network/ipv4"
	"gvisor.dev/gvisor/pkg/tcpip/stack"
	"gvisor.dev/gvisor/pkg/tcpip/transport/icmp"
	"gvisor.dev/gvisor/pkg/tcpip/transport/tcp"
	"gvisor.dev/gvisor/pkg/tcpip/transport/udp"
	"gvisor.dev/gvisor/pkg/waiter"
)

const (
	nic = 1

	// The new phone's side of the tunnel, and the DNS server its apps are told to use.
	tunnelDNS = "172.19.0.2"

	dialTime    = 15 * time.Second
	halfClosed  = 5 * time.Minute  // how long one direction may stay silent after the other has ended
	udpIdle     = 90 * time.Second // long enough for a quiet call, short enough not to pile up
	dnsTime     = 5 * time.Second
	maxUDP      = 768
	maxTCPOpen  = 1024
	copyBuffer  = 32 << 10
	udpMaxBytes = 65535
)

// uplink is the one network the traffic may leave through. Zero means "none": everything is refused then, because
// falling back to the phone's own connection would show the modem's address.
type uplink struct {
	handle uint64
	dns    []netip.AddrPort
}

// sim carries the traffic of the new phone's apps over the SIM's network and nothing else. The apps' packets arrive
// on a tun interface; gVisor ends their TCP connections here, and each one is opened again on a real socket that is
// tied to the SIM's network before it connects.
type sim struct {
	tun   *os.File
	mtu   int
	stack *stack.Stack
	link  *channel.Endpoint
	bind  func(handle uint64, fd int) error // ties a socket to a network; an error means the socket is not used
	up    atomic.Pointer[uplink]
	dns   netip.Addr

	ctx  context.Context
	stop context.CancelFunc

	mu    sync.Mutex
	conns map[*tcpPair]struct{}
	flows map[netip.AddrPort]*udpFlow

	sent, received atomic.Uint64
}

func startSim(fd, mtu int, bind func(uint64, int) error) (*sim, error) {
	if err := unix.SetNonblock(fd, true); err != nil {
		unix.Close(fd)
		return nil, err
	}
	m := &sim{
		tun:   os.NewFile(uintptr(fd), "tun"),
		mtu:   mtu,
		bind:  bind,
		dns:   netip.MustParseAddr(tunnelDNS),
		conns: map[*tcpPair]struct{}{},
		flows: map[netip.AddrPort]*udpFlow{},
	}
	m.up.Store(&uplink{})
	m.ctx, m.stop = context.WithCancel(context.Background())
	m.stack = stack.New(stack.Options{
		NetworkProtocols:   []stack.NetworkProtocolFactory{ipv4.NewProtocol},
		TransportProtocols: []stack.TransportProtocolFactory{tcp.NewProtocol, udp.NewProtocol, icmp.NewProtocol4},
	})
	m.link = channel.New(2048, uint32(mtu), "")
	if err := m.setup(); err != nil {
		m.close()
		return nil, err
	}
	go m.readTun()
	go m.writeTun()
	return m, nil
}

func (m *sim) setup() error {
	if e := m.stack.CreateNIC(nic, m.link); e != nil {
		return errors.New(e.String())
	}
	// Answer for every address on the internet: each connection is ours to carry.
	if e := m.stack.SetPromiscuousMode(nic, true); e != nil {
		return errors.New(e.String())
	}
	if e := m.stack.SetSpoofing(nic, true); e != nil {
		return errors.New(e.String())
	}
	m.stack.SetRouteTable([]tcpip.Route{{Destination: header.IPv4EmptySubnet, NIC: nic}})
	sack := tcpip.TCPSACKEnabled(true)
	m.stack.SetTransportProtocolOption(tcp.ProtocolNumber, &sack)
	receive := tcpip.TCPReceiveBufferSizeRangeOption{Min: 4 << 10, Default: 256 << 10, Max: 4 << 20}
	m.stack.SetTransportProtocolOption(tcp.ProtocolNumber, &receive)
	send := tcpip.TCPSendBufferSizeRangeOption{Min: 4 << 10, Default: 256 << 10, Max: 4 << 20}
	m.stack.SetTransportProtocolOption(tcp.ProtocolNumber, &send)
	forward := tcp.NewForwarder(m.stack, 0, maxTCPOpen, m.tcp)
	m.stack.SetTransportProtocolHandler(tcp.ProtocolNumber, forward.HandlePacket)
	m.stack.SetTransportProtocolHandler(udp.ProtocolNumber, m.udp)
	return nil
}

// setUplink moves to another network, or to none. What was open on the old one is ended at once, so that apps
// connect again instead of waiting on a connection that can no longer move.
func (m *sim) setUplink(handle uint64, dns []netip.AddrPort) {
	old := m.up.Swap(&uplink{handle: handle, dns: dns})
	if old.handle == handle {
		return
	}
	m.mu.Lock()
	conns, flows := m.conns, m.flows
	m.conns, m.flows = map[*tcpPair]struct{}{}, map[netip.AddrPort]*udpFlow{}
	m.mu.Unlock()
	for c := range conns {
		c.abort()
	}
	for _, f := range flows {
		f.conn.Close()
	}
}

func (m *sim) close() {
	m.stop()
	m.setUplink(0, nil)
	m.tun.Close()
	m.link.Close()
	m.stack.Close()
}

// ---------------------------------------------------------------- between the tun interface and gVisor

func (m *sim) readTun() {
	b := make([]byte, 65536)
	for {
		n, err := m.tun.Read(b)
		if err != nil {
			if m.ctx.Err() != nil || errors.Is(err, os.ErrClosed) {
				return
			}
			if errors.Is(err, unix.EINTR) || errors.Is(err, unix.EAGAIN) {
				continue
			}
			logf("tun read: %v", err)
			return
		}
		if n < header.IPv4MinimumSize || b[0]>>4 != 4 {
			continue // only IPv4 is offered to the apps, and Android blocks the rest
		}
		m.sent.Add(uint64(n))
		p := stack.NewPacketBuffer(stack.PacketBufferOptions{Payload: buffer.MakeWithData(b[:n])})
		m.link.InjectInbound(header.IPv4ProtocolNumber, p)
		p.DecRef()
	}
}

func (m *sim) writeTun() {
	b := make([]byte, 0, 65536)
	for {
		p := m.link.ReadContext(m.ctx)
		if p == nil {
			return
		}
		b = b[:0]
		for _, s := range p.AsSlices() {
			b = append(b, s...)
		}
		p.DecRef()
		m.write(b)
	}
}

func (m *sim) write(packet []byte) {
	if _, err := m.tun.Write(packet); err == nil {
		m.received.Add(uint64(len(packet)))
	}
}

// ---------------------------------------------------------------- sockets on the chosen network

// dialer opens sockets that belong to u's network. One that cannot be tied to it is closed, never used.
func (m *sim) dialer(u *uplink) *net.Dialer {
	return &net.Dialer{Timeout: dialTime, KeepAlive: -1, Control: m.control(u)}
}

func (m *sim) control(u *uplink) func(string, string, syscall.RawConn) error {
	return func(_, _ string, raw syscall.RawConn) error {
		if u.handle == 0 {
			return unix.ENETUNREACH
		}
		var failed error
		if err := raw.Control(func(fd uintptr) { failed = m.bind(u.handle, int(fd)) }); err != nil {
			return err
		}
		return failed
	}
}

func (m *sim) reach(ctx context.Context, to string) (net.Conn, error) {
	u := m.up.Load()
	return dialer(func(ctx context.Context, network string, to netip.AddrPort) (net.Conn, error) {
		return m.dialer(u).DialContext(ctx, network, to.String())
	}).reach(ctx, "ip4", u.dns, to)
}

// ---------------------------------------------------------------- TCP

type tcpPair struct {
	app    tcpip.Endpoint
	remote net.Conn
}

func (p *tcpPair) abort() {
	p.app.Abort()
	p.remote.Close()
}

func (m *sim) tcp(r *tcp.ForwarderRequest) {
	id := r.ID()
	to := netip.AddrPortFrom(address(id.LocalAddress), id.LocalPort)
	u := m.up.Load()
	remote, err := m.dialTCP(u, to)
	if err != nil {
		r.Complete(true) // the app sees the same "refused" it would see on a real phone
		return
	}
	var events waiter.Queue
	app, e := r.CreateEndpoint(&events)
	r.Complete(e != nil)
	if e != nil {
		remote.Close()
		return
	}
	pair := &tcpPair{app, remote}
	m.mu.Lock()
	current := m.up.Load() == u || m.up.Load().handle == u.handle
	if current {
		m.conns[pair] = struct{}{}
	}
	m.mu.Unlock()
	if !current {
		pair.abort()
		return
	}
	join(gonet.NewTCPConn(&events, app), remote)
	m.mu.Lock()
	delete(m.conns, pair)
	m.mu.Unlock()
}

func (m *sim) dialTCP(u *uplink, to netip.AddrPort) (net.Conn, error) {
	if to.Addr() != m.dns {
		return m.dialer(u).DialContext(m.ctx, "tcp4", to.String())
	}
	if to.Port() != 53 {
		return nil, unix.ECONNREFUSED // no encrypted DNS here; Android then asks in the ordinary way
	}
	err := error(unix.ENETUNREACH)
	for _, server := range u.dns {
		var c net.Conn
		if c, err = m.dialer(u).DialContext(m.ctx, "tcp", server.String()); err == nil {
			return c, nil
		}
	}
	return nil, err
}

type half interface {
	net.Conn
	CloseWrite() error
}

// join copies both ways until both ends are done. One end may finish sending long before the other.
func join(app half, remote net.Conn) {
	var ended atomic.Bool
	var wg sync.WaitGroup
	one := func(to, from half) {
		defer wg.Done()
		b := make([]byte, copyBuffer)
		for {
			if ended.Load() {
				from.SetReadDeadline(time.Now().Add(halfClosed))
			}
			n, err := from.Read(b)
			if n > 0 {
				if _, werr := to.Write(b[:n]); werr != nil {
					break
				}
			}
			if err != nil {
				break
			}
		}
		if !ended.Swap(true) {
			to.SetReadDeadline(time.Now().Add(halfClosed)) // wakes the other direction to notice
		}
		to.CloseWrite()
	}
	wg.Add(2)
	go one(remote.(half), app)
	one(app, remote.(half))
	wg.Wait()
	app.Close()
	remote.Close()
}

// ---------------------------------------------------------------- UDP

// udpFlow is one socket for one port of an app, whoever it talks to. Calls need this: the other caller has to see
// the same port the app was told about by a server elsewhere.
type udpFlow struct {
	conn *net.UDPConn
	last atomic.Int64
}

func (m *sim) udp(id stack.TransportEndpointID, p *stack.PacketBuffer) bool {
	from := netip.AddrPortFrom(address(id.RemoteAddress), id.RemotePort)
	to := netip.AddrPortFrom(address(id.LocalAddress), id.LocalPort)
	data := p.Data().AsRange().ToSlice()
	if to.Addr() == m.dns {
		if to.Port() == 53 {
			go m.askDNS(from, to, data)
			return true
		}
		return false // "port unreachable"
	}
	if !to.Addr().IsGlobalUnicast() || to.Addr().Is4() && to.Addr() == netip.AddrFrom4([4]byte{255, 255, 255, 255}) {
		return true // multicast and broadcast belong to a local network, which the new phone does not have
	}
	f := m.flow(from)
	if f == nil {
		return true
	}
	f.last.Store(time.Now().UnixNano())
	f.conn.WriteToUDPAddrPort(data, to)
	return true
}

func (m *sim) flow(from netip.AddrPort) *udpFlow {
	m.mu.Lock()
	defer m.mu.Unlock()
	if f := m.flows[from]; f != nil {
		return f
	}
	u := m.up.Load()
	if u.handle == 0 {
		return nil
	}
	if len(m.flows) >= maxUDP {
		m.dropOldest()
	}
	lc := net.ListenConfig{Control: m.control(u)}
	c, err := lc.ListenPacket(m.ctx, "udp4", "0.0.0.0:0")
	if err != nil {
		return nil
	}
	f := &udpFlow{conn: c.(*net.UDPConn)}
	f.last.Store(time.Now().UnixNano())
	m.flows[from] = f
	go m.answers(from, f)
	return f
}

// dropOldest makes room for a new flow. m.mu is held.
func (m *sim) dropOldest() {
	var oldest netip.AddrPort
	var at int64
	for k, f := range m.flows {
		if t := f.last.Load(); at == 0 || t < at {
			oldest, at = k, t
		}
	}
	if f := m.flows[oldest]; f != nil {
		f.conn.Close()
		delete(m.flows, oldest)
	}
}

func (m *sim) answers(app netip.AddrPort, f *udpFlow) {
	b := make([]byte, udpMaxBytes)
	for {
		f.conn.SetReadDeadline(time.Unix(0, f.last.Load()).Add(udpIdle))
		n, from, err := f.conn.ReadFromUDPAddrPort(b)
		if err != nil {
			var timeout net.Error
			if errors.As(err, &timeout) && timeout.Timeout() && time.Since(time.Unix(0, f.last.Load())) < udpIdle {
				continue // the app sent something meanwhile
			}
			if errors.Is(err, unix.ECONNREFUSED) {
				continue // one server said no; the port still serves the others
			}
			break
		}
		f.last.Store(time.Now().UnixNano())
		m.write(udpPacket(netip.AddrPortFrom(from.Addr().Unmap(), from.Port()), app, b[:n]))
	}
	f.conn.Close()
	m.mu.Lock()
	if m.flows[app] == f {
		delete(m.flows, app)
	}
	m.mu.Unlock()
}

// ---------------------------------------------------------------- DNS

// askDNS passes a question to the SIM's own DNS servers and hands back the first answer.
func (m *sim) askDNS(app, us netip.AddrPort, question []byte) {
	if len(question) < 12 {
		return
	}
	u := m.up.Load()
	answer := make(chan []byte, len(u.dns)+1)
	ctx, done := context.WithTimeout(m.ctx, dnsTime)
	defer done()
	var wg sync.WaitGroup
	for _, server := range u.dns {
		wg.Add(1)
		go func() {
			defer wg.Done()
			if a := m.askOne(ctx, u, server, question); a != nil {
				answer <- a
			}
		}()
	}
	go func() {
		wg.Wait()
		answer <- failure(question)
	}()
	select {
	case a := <-answer:
		m.write(udpPacket(us, app, a))
	case <-ctx.Done():
	}
}

func (m *sim) askOne(ctx context.Context, u *uplink, server netip.AddrPort, question []byte) []byte {
	c, err := m.dialer(u).DialContext(ctx, "udp", server.String())
	if err != nil {
		return nil
	}
	defer c.Close()
	defer context.AfterFunc(ctx, func() { c.Close() })()
	if _, err = c.Write(question); err != nil {
		return nil
	}
	b := make([]byte, udpMaxBytes)
	for {
		n, err := c.Read(b)
		if err != nil {
			return nil
		}
		if n >= 12 && b[0] == question[0] && b[1] == question[1] {
			return b[:n]
		}
	}
}

// failure is "server failure" for a question, so that apps say "no internet" now rather than after a long wait.
func failure(question []byte) []byte {
	a := append([]byte(nil), question...)
	a[2] |= 0x80                // an answer
	a[3] = a[3]&0x70 | 0x80 | 2 // recursion available, server failure
	return a
}

// ---------------------------------------------------------------- packets

func address(a tcpip.Address) netip.Addr {
	v, _ := netip.AddrFromSlice(a.AsSlice())
	return v.Unmap()
}

func udpPacket(from, to netip.AddrPort, data []byte) []byte {
	const ipLen, udpLen = header.IPv4MinimumSize, header.UDPMinimumSize
	b := make([]byte, ipLen+udpLen+len(data))
	copy(b[ipLen+udpLen:], data)
	src, dst := tcpip.AddrFrom4(from.Addr().As4()), tcpip.AddrFrom4(to.Addr().As4())
	ip := header.IPv4(b)
	ip.Encode(&header.IPv4Fields{
		TotalLength: uint16(len(b)),
		TTL:         64,
		Protocol:    uint8(udp.ProtocolNumber),
		SrcAddr:     src,
		DstAddr:     dst,
	})
	ip.SetChecksum(^ip.CalculateChecksum())
	u := header.UDP(b[ipLen:])
	u.Encode(&header.UDPFields{SrcPort: from.Port(), DstPort: to.Port(), Length: uint16(udpLen + len(data))})
	sum := header.PseudoHeaderChecksum(udp.ProtocolNumber, src, dst, uint16(udpLen+len(data)))
	total := ^checksum(b[ipLen:], sum)
	if total == 0 {
		total = 0xffff // zero would mean "no checksum"
	}
	u.SetChecksum(total)
	return b
}

func checksum(b []byte, start uint16) uint16 {
	sum := uint32(start)
	for len(b) > 1 {
		sum += uint32(binary.BigEndian.Uint16(b))
		b = b[2:]
	}
	if len(b) == 1 {
		sum += uint32(b[0]) << 8
	}
	for sum > 0xffff {
		sum = sum>>16 + sum&0xffff
	}
	return uint16(sum)
}
