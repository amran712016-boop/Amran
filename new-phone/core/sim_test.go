package main

import (
	"bytes"
	"crypto/rand"
	"crypto/sha256"
	"encoding/binary"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/netip"
	"os"
	"os/exec"
	"runtime"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"
	"unsafe"

	"golang.org/x/sys/unix"
)

// The tests put the "apps" in a network namespace of their own whose only way out is the tun interface, as Android
// does with the new phone's apps. Whatever they reach, they reach through this code.

type phone struct {
	t   *testing.T
	ns  int // the apps' namespace
	fd  int
	sim *sim
}

func inside(t *testing.T, ns int, f func()) {
	t.Helper()
	done := make(chan struct{})
	go func() {
		defer close(done)
		runtime.LockOSThread() // never unlocked: the thread is thrown away with its namespace
		if err := unix.Setns(ns, unix.CLONE_NEWNET); err != nil {
			t.Error(err)
			return
		}
		f()
	}()
	<-done
}

func newPhone(t *testing.T, bind func(uint64, int) error) *phone {
	t.Helper()
	if os.Getuid() != 0 {
		t.Skip("needs root, for a tun interface")
	}
	p := &phone{t: t}
	ready := make(chan error)
	go func() {
		runtime.LockOSThread()
		ready <- func() error {
			if err := unix.Unshare(unix.CLONE_NEWNET); err != nil {
				return err
			}
			var err error
			if p.ns, err = unix.Open("/proc/thread-self/ns/net", unix.O_RDONLY|unix.O_CLOEXEC, 0); err != nil {
				return err
			}
			if p.fd, err = unix.Open("/dev/net/tun", unix.O_RDWR|unix.O_CLOEXEC, 0); err != nil {
				return err
			}
			var r struct {
				name  [16]byte
				flags uint16
				_     [22]byte
			}
			copy(r.name[:], "tun0")
			r.flags = unix.IFF_TUN | unix.IFF_NO_PI
			if _, _, e := unix.Syscall(unix.SYS_IOCTL, uintptr(p.fd), unix.TUNSETIFF, uintptr(unsafe.Pointer(&r))); e != 0 {
				return e
			}
			for _, c := range []string{"link set lo up", "addr add 172.19.0.1/30 dev tun0", "link set tun0 mtu 1500 up", "route add default dev tun0"} {
				if out, err := exec.Command("ip", strings.Fields(c)...).CombinedOutput(); err != nil {
					return fmt.Errorf("ip %s: %v %s", c, err, out)
				}
			}
			return nil
		}()
	}()
	if err := <-ready; err != nil {
		t.Skip("no tun interface here: ", err)
	}
	s, err := startSim(p.fd, 1500, bind)
	if err != nil {
		t.Fatal(err)
	}
	p.sim = s
	t.Cleanup(func() { s.close(); unix.Close(p.ns) })
	return p
}

// hostAddress is an address of this machine that is not loopback, so that the apps' packets to it use the tunnel.
func hostAddress(t *testing.T) string {
	a, err := net.InterfaceAddrs()
	if err != nil {
		t.Fatal(err)
	}
	for _, x := range a {
		if n, ok := x.(*net.IPNet); ok && n.IP.To4() != nil && !n.IP.IsLoopback() {
			return n.IP.String()
		}
	}
	t.Skip("no address to test with")
	return ""
}

func anyNetwork(uint64, int) error { return nil }

func (p *phone) dial(network, to string) (c net.Conn, err error) {
	inside(p.t, p.ns, func() { c, err = net.DialTimeout(network, to, 5*time.Second) })
	return
}

func TestDownloadAndUpload(t *testing.T) {
	p := newPhone(t, anyNetwork)
	p.sim.setUplink(7, nil)
	data := make([]byte, 64<<20)
	rand.Read(data)
	want := sha256.Sum256(data)
	l, err := net.Listen("tcp4", hostAddress(t)+":0")
	if err != nil {
		t.Fatal(err)
	}
	defer l.Close()
	go http.Serve(l, http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Method == "POST" {
			h := sha256.New()
			io.Copy(h, r.Body)
			w.Write(h.Sum(nil))
			return
		}
		w.Write(data)
	}))
	c := http.Client{Transport: &http.Transport{Dial: p.dial}}
	start := time.Now()
	r, err := c.Get("http://" + l.Addr().String())
	if err != nil {
		t.Fatal(err)
	}
	got, err := io.ReadAll(r.Body)
	if err != nil || sha256.Sum256(got) != want {
		t.Fatalf("download came out different: %d bytes, %v", len(got), err)
	}
	t.Logf("download %.0f Mbit/s", float64(len(data))*8/1e6/time.Since(start).Seconds())
	start = time.Now()
	r, err = c.Post("http://"+l.Addr().String(), "", bytes.NewReader(data))
	if err != nil {
		t.Fatal(err)
	}
	if sum, _ := io.ReadAll(r.Body); !bytes.Equal(sum, want[:]) {
		t.Fatal("upload came out different")
	}
	t.Logf("upload %.0f Mbit/s", float64(len(data))*8/1e6/time.Since(start).Seconds())
}

func TestManyConnectionsAtOnce(t *testing.T) {
	p := newPhone(t, anyNetwork)
	p.sim.setUplink(7, nil)
	l, err := net.Listen("tcp4", hostAddress(t)+":0")
	if err != nil {
		t.Fatal(err)
	}
	defer l.Close()
	go func() {
		for {
			c, err := l.Accept()
			if err != nil {
				return
			}
			go func() { io.Copy(c, c); c.Close() }()
		}
	}()
	var wg sync.WaitGroup
	var bad atomic.Int32
	for i := range 300 {
		wg.Add(1)
		go func() {
			defer wg.Done()
			c, err := p.dial("tcp4", l.Addr().String())
			if err != nil {
				bad.Add(1)
				return
			}
			defer c.Close()
			msg := bytes.Repeat([]byte{byte(i)}, 20000)
			go func() { c.Write(msg); c.(*net.TCPConn).CloseWrite() }() // half closed: the answer still comes
			c.SetDeadline(time.Now().Add(20 * time.Second))
			if got, err := io.ReadAll(c); err != nil || !bytes.Equal(got, msg) {
				bad.Add(1)
			}
		}()
	}
	wg.Wait()
	if n := bad.Load(); n > 0 {
		t.Fatalf("%d of 300 connections failed", n)
	}
	deadline := time.Now().Add(5 * time.Second)
	for {
		p.sim.mu.Lock()
		open := len(p.sim.conns)
		p.sim.mu.Unlock()
		if open == 0 {
			break
		}
		if time.Now().After(deadline) {
			t.Fatalf("%d connections were left open", open)
		}
		time.Sleep(20 * time.Millisecond)
	}
}

// One after the other in a few lanes, and with a new tunnel now and then, as when the user changes the source.
func TestManyConnectionsInARow(t *testing.T) {
	l, err := net.Listen("tcp4", hostAddress(t)+":0")
	if err != nil {
		t.Fatal(err)
	}
	defer l.Close()
	go func() {
		for {
			c, err := l.Accept()
			if err != nil {
				return
			}
			go func() { io.Copy(c, c); c.Close() }()
		}
	}()
	var bad atomic.Int32
	for range 10 {
		p := newPhone(t, anyNetwork)
		p.sim.setUplink(7, nil)
		var wg sync.WaitGroup
		for range 16 {
			wg.Go(func() {
				inside(t, p.ns, func() {
					for range 100 {
						c, err := net.DialTimeout("tcp4", l.Addr().String(), 5*time.Second)
						if err != nil {
							bad.Add(1)
							continue
						}
						c.SetDeadline(time.Now().Add(5 * time.Second))
						c.Write([]byte("hello"))
						c.(*net.TCPConn).CloseWrite()
						if b, err := io.ReadAll(c); err != nil || string(b) != "hello" {
							bad.Add(1)
						}
						c.Close()
					}
				})
			})
		}
		wg.Wait()
	}
	if n := bad.Load(); n > 0 {
		t.Fatalf("%d of 16000 connections failed", n)
	}
}

func TestRefusedPortIsRefused(t *testing.T) {
	p := newPhone(t, anyNetwork)
	p.sim.setUplink(7, nil)
	start := time.Now()
	_, err := p.dial("tcp4", hostAddress(t)+":9")
	if err == nil || !strings.Contains(err.Error(), "refused") || time.Since(start) > time.Second {
		t.Fatalf("got %v after %v", err, time.Since(start))
	}
}

// Without the SIM nothing may leave, and what was open must end: never through another network.
func TestNothingLeavesWithoutTheSIM(t *testing.T) {
	var binds atomic.Int32
	var refuse atomic.Bool
	p := newPhone(t, func(h uint64, fd int) error {
		if h == 0 {
			t.Error("a socket was opened with no network")
		}
		binds.Add(1)
		if refuse.Load() {
			return unix.ENONET
		}
		return nil
	})
	host := hostAddress(t)
	l, err := net.Listen("tcp4", host+":0")
	if err != nil {
		t.Fatal(err)
	}
	defer l.Close()
	var seen atomic.Int32
	go func() {
		for {
			c, err := l.Accept()
			if err != nil {
				return
			}
			seen.Add(1)
			go io.Copy(io.Discard, c)
		}
	}()
	u, err := net.ListenPacket("udp4", host+":0")
	if err != nil {
		t.Fatal(err)
	}
	defer u.Close()
	var datagrams atomic.Int32
	go func() {
		b := make([]byte, 100)
		for {
			if _, _, err := u.ReadFrom(b); err != nil {
				return
			}
			datagrams.Add(1)
		}
	}()
	tryAll := func() (err error) {
		var c net.Conn
		if c, err = p.dial("tcp4", l.Addr().String()); err == nil {
			c.Close()
		}
		if d, e := p.dial("udp4", u.LocalAddr().String()); e == nil {
			d.Write([]byte("x"))
			d.Close()
		}
		time.Sleep(200 * time.Millisecond)
		return
	}
	if tryAll() == nil || seen.Load() != 0 || datagrams.Load() != 0 || binds.Load() != 0 {
		t.Fatal("something left before any network was chosen")
	}
	p.sim.setUplink(7, nil)
	open, err := p.dial("tcp4", l.Addr().String())
	if err != nil {
		t.Fatal(err)
	}
	if err := tryAll(); err != nil || seen.Load() != 2 || datagrams.Load() != 1 {
		t.Fatalf("with the SIM: %v, %d connections, %d datagrams", err, seen.Load(), datagrams.Load())
	}
	p.sim.setUplink(0, nil)
	open.SetReadDeadline(time.Now().Add(3 * time.Second))
	if _, err := open.Read(make([]byte, 1)); err == nil || strings.Contains(err.Error(), "timeout") {
		t.Fatalf("the open connection outlived the SIM: %v", err)
	}
	if tryAll() == nil || seen.Load() != 2 || datagrams.Load() != 1 {
		t.Fatal("something left after the SIM was gone")
	}
	refuse.Store(true) // the network is there but Android will not tie the socket to it
	p.sim.setUplink(8, nil)
	if tryAll() == nil || seen.Load() != 2 || datagrams.Load() != 1 {
		t.Fatal("a socket that was not tied to the SIM was used")
	}
}

func TestOnePortForAllServers(t *testing.T) {
	p := newPhone(t, anyNetwork)
	p.sim.setUplink(7, nil)
	host := hostAddress(t)
	var seen [2]netip.AddrPort
	var servers [2]*net.UDPConn
	for i := range servers {
		c, err := net.ListenPacket("udp4", host+":0")
		if err != nil {
			t.Fatal(err)
		}
		servers[i] = c.(*net.UDPConn)
		defer c.Close()
	}
	var app net.PacketConn
	var err error
	inside(t, p.ns, func() { app, err = net.ListenPacket("udp4", "172.19.0.1:0") })
	if err != nil {
		t.Fatal(err)
	}
	defer app.Close()
	b := make([]byte, 4000)
	big := bytes.Repeat([]byte("call"), 700) // larger than one packet: fragments both ways
	for i, s := range servers {
		if _, err := app.WriteTo(big, s.LocalAddr()); err != nil {
			t.Fatal(err)
		}
		s.SetReadDeadline(time.Now().Add(3 * time.Second))
		n, from, err := s.ReadFromUDPAddrPort(b)
		if err != nil || !bytes.Equal(b[:n], big) {
			t.Fatalf("server %d: %d bytes, %v", i, n, err)
		}
		seen[i] = from
	}
	if seen[0] != seen[1] {
		t.Fatalf("two servers saw two addresses: %v", seen)
	}
	// The second server answers on the port the first one saw.
	servers[1].WriteToUDPAddrPort(big, seen[0])
	app.SetReadDeadline(time.Now().Add(3 * time.Second))
	n, from, err := app.ReadFrom(b)
	if err != nil || !bytes.Equal(b[:n], big) || from.String() != servers[1].LocalAddr().String() {
		t.Fatalf("answer: %d bytes from %v, %v", n, from, err)
	}
}

func question(id uint16, name string) []byte {
	q := binary.BigEndian.AppendUint16(nil, id)
	q = append(q, 1, 0, 0, 1, 0, 0, 0, 0, 0, 0)
	for _, part := range strings.Split(name, ".") {
		q = append(append(q, byte(len(part))), part...)
	}
	return append(q, 0, 0, 1, 0, 1)
}

func TestDNSGoesToTheSIMsServers(t *testing.T) {
	p := newPhone(t, anyNetwork)
	silent, _ := net.ListenPacket("udp4", "127.0.0.1:0")
	defer silent.Close()
	server, _ := net.ListenPacket("udp4", "127.0.0.1:0")
	defer server.Close()
	go func() {
		b := make([]byte, 512)
		for {
			n, from, err := server.ReadFrom(b)
			if err != nil {
				return
			}
			b[2] |= 0x80
			server.WriteTo(append(b[:n:n], "answer"...), from)
		}
	}()
	ask := func(id uint16) ([]byte, time.Duration) {
		c, err := p.dial("udp4", tunnelDNS+":53")
		if err != nil {
			t.Fatal(err)
		}
		defer c.Close()
		start := time.Now()
		c.Write(question(id, "example.com"))
		c.SetReadDeadline(time.Now().Add(3 * time.Second))
		b := make([]byte, 600)
		n, err := c.Read(b)
		if err != nil {
			t.Fatal(err)
		}
		return b[:n], time.Since(start)
	}
	a, took := ask(0x1234)
	if a[0] != 0x12 || a[1] != 0x34 || a[3]&15 != 2 || took > time.Second {
		t.Fatalf("with no network a question should fail at once: % x after %v", a[:4], took)
	}
	p.sim.setUplink(7, []netip.AddrPort{
		netip.MustParseAddrPort(silent.LocalAddr().String()), netip.MustParseAddrPort(server.LocalAddr().String())})
	a, took = ask(0x4321)
	if !bytes.HasSuffix(a, []byte("answer")) || took > time.Second {
		t.Fatalf("got %q after %v", a, took)
	}
	if _, err := p.dial("tcp4", tunnelDNS+":853"); err == nil {
		t.Fatal("nothing should listen for encrypted DNS")
	}
}

// names is a DNS server that knows one address, and answers every question with it.
func names(t *testing.T, c net.PacketConn, ip string) {
	go func() {
		b := make([]byte, 512)
		for {
			n, from, err := c.ReadFrom(b)
			if err != nil {
				return
			}
			end := 12
			for end < n && b[end] != 0 {
				end += int(b[end]) + 1
			}
			a := append([]byte{b[0], b[1], 0x81, 0x80, 0, 1, 0, 1, 0, 0, 0, 0}, b[12:end+5]...)
			a = append(a, 0xc0, 12, 0, 1, 0, 1, 0, 0, 0, 60, 0, 4)
			a = append(a, netip.MustParseAddr(ip).AsSlice()...)
			c.WriteTo(a, from)
		}
	}()
	t.Cleanup(func() { c.Close() })
}

// through asks url by way of the door of tunnel, as the app does: from a port it already holds.
//
// It is the one to close the connection. A server that does so remembers the port for a minute, and the one of these tests
// answers nothing that comes from there meanwhile: ports are chosen by chance, so sooner or later one comes twice.
func through(t *testing.T, w tunnel, url, to string) (string, error) {
	t.Helper()
	here := [4]byte{127, 0, 0, 1}
	s, err := unix.Socket(unix.AF_INET, unix.SOCK_STREAM|unix.SOCK_CLOEXEC, 0)
	if err != nil {
		t.Fatal(err)
	}
	mine := os.NewFile(uintptr(s), "")
	defer mine.Close()
	if err := unix.Bind(s, &unix.SockaddrInet4{Addr: here}); err != nil {
		t.Fatal(err)
	}
	from, err := unix.Getsockname(s)
	if err != nil {
		t.Fatal(err)
	}
	port, err := door(w, from.(*unix.SockaddrInet4).Port, to)
	if err != nil {
		return "", err
	}
	// Another app is quicker, and gets nothing.
	if c, err := net.Dial("tcp4", fmt.Sprintf("127.0.0.1:%d", port)); err == nil {
		c.SetDeadline(time.Now().Add(3 * time.Second))
		fmt.Fprintf(c, "GET / HTTP/1.0\r\n\r\n")
		if b, _ := io.ReadAll(c); len(b) > 0 {
			t.Fatalf("another app got through the door: %q", b)
		}
		c.Close()
	}
	c := http.Client{Timeout: 10 * time.Second, Transport: &http.Transport{Dial: func(string, string) (net.Conn, error) {
		if err := unix.Connect(s, &unix.SockaddrInet4{Port: port, Addr: here}); err != nil {
			return nil, err
		}
		return net.FileConn(mine)
	}}}
	defer c.CloseIdleConnections()
	r, err := c.Get(url)
	if err != nil {
		return "", err
	}
	defer r.Body.Close()
	b, err := io.ReadAll(r.Body)
	return string(b), err
}

// What this app asks for itself uses the SIM and the SIM's DNS servers, and nothing else.
func TestDoorThroughTheSIM(t *testing.T) {
	var tied atomic.Int32
	p := newPhone(t, func(h uint64, _ int) error {
		if h != 7 {
			t.Errorf("tied to network %d", h)
		}
		tied.Add(1)
		return nil
	})
	host := hostAddress(t)
	l, err := net.Listen("tcp4", host+":0")
	if err != nil {
		t.Fatal(err)
	}
	defer l.Close()
	go http.Serve(l, http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) { io.WriteString(w, "seen "+r.Host) }))
	port := l.Addr().(*net.TCPAddr).Port
	if _, err := through(t, p.sim, "http://which.example/", fmt.Sprintf("which.example:%d", port)); err == nil {
		t.Fatal("it got out before there was a network")
	}
	silent, _ := net.ListenPacket("udp4", "127.0.0.1:0")
	defer silent.Close()
	server, _ := net.ListenPacket("udp4", "127.0.0.1:0")
	names(t, server, host)
	p.sim.setUplink(7, []netip.AddrPort{
		netip.MustParseAddrPort(silent.LocalAddr().String()), netip.MustParseAddrPort(server.LocalAddr().String())})
	start := time.Now()
	if got, err := through(t, p.sim, "http://which.example/", fmt.Sprintf("which.example:%d", port)); err != nil || got != "seen which.example" {
		t.Fatalf("%q, %v", got, err)
	}
	// (one to a DNS server and one to the site; with an answer from one server at once, the other may never be asked)
	if d := time.Since(start); d > time.Second || tied.Load() < 2 {
		t.Fatalf("it took %v with %d sockets tied to the SIM", d, tied.Load())
	}
	p.sim.setUplink(0, nil)
	if _, err := through(t, p.sim, "http://which.example/", fmt.Sprintf("%s:%d", host, port)); err == nil {
		t.Fatal("it got out without the SIM")
	}
}
