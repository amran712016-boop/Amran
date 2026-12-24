package main

import (
	"context"
	"net"
	"net/netip"
	"time"
)

const askTime = 7 * time.Second

// door lets this app itself ask the internet something through a tunnel of its own. Android keeps the app that carries
// the tunnel out of it, so what it asked in the ordinary way would leave with the modem's address.
//
// It connects to a place outside through t, and joins to that the one connection which then comes to the port it returns
// from the port `from` of this device. The caller holds that port already, so no other app can slip in.
func door(t tunnel, from int, to string) (int, error) {
	ctx, done := context.WithTimeout(context.Background(), askTime)
	defer done()
	outside, err := t.reach(ctx, to)
	if err != nil {
		return 0, err
	}
	l, err := net.Listen("tcp4", "127.0.0.1:0")
	if err != nil {
		outside.Close()
		return 0, err
	}
	l.(*net.TCPListener).SetDeadline(time.Now().Add(askTime))
	go func() {
		defer l.Close()
		for {
			c, err := l.Accept()
			if err != nil {
				outside.Close()
				return
			}
			if c.RemoteAddr().(*net.TCPAddr).Port != from {
				c.Close()
				continue
			}
			l.Close()
			join(c.(*net.TCPConn), outside)
			return
		}
	}()
	return l.Addr().(*net.TCPAddr).Port, nil
}

// dialer opens a "tcp" or "udp" connection that leads nowhere but through one tunnel.
type dialer func(ctx context.Context, network string, to netip.AddrPort) (net.Conn, error)

// reach connects to "name:port" as an app would: it asks the tunnel's own DNS servers, all at once, where that is. kind
// is "ip4" or "ip6", whichever the tunnel carries.
func (dial dialer) reach(ctx context.Context, kind string, dns []netip.AddrPort, to string) (net.Conn, error) {
	host, service, err := net.SplitHostPort(to)
	if err != nil {
		return nil, err
	}
	port, err := net.LookupPort("tcp", service)
	if err != nil {
		return nil, err
	}
	if ip, err := netip.ParseAddr(host); err == nil {
		return dial(ctx, "tcp", netip.AddrPortFrom(ip, uint16(port)))
	}
	type answer struct {
		all []netip.Addr
		err error
	}
	asking, enough := context.WithCancel(ctx)
	defer enough()
	answers := make(chan answer, len(dns))
	for _, server := range dns {
		go func() {
			one := net.Resolver{PreferGo: true, Dial: func(ctx context.Context, network, _ string) (net.Conn, error) {
				return dial(ctx, network, server)
			}}
			all, err := one.LookupNetIP(asking, kind, host)
			answers <- answer{all, err}
		}()
	}
	err = &net.DNSError{Err: "no server to ask", Name: host}
	for range dns {
		a := <-answers
		if err = a.err; err != nil {
			continue
		}
		var c net.Conn
		for _, ip := range a.all {
			if c, err = dial(ctx, "tcp", netip.AddrPortFrom(ip.Unmap(), uint16(port))); err == nil {
				return c, nil
			}
		}
		break
	}
	return nil, err
}
