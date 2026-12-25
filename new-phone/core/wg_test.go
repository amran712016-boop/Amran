package main

import (
	"bufio"
	"crypto/ecdh"
	"crypto/rand"
	"encoding/hex"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/netip"
	"strings"
	"sync"
	"sync/atomic"
	"testing"
	"time"

	"golang.org/x/sys/unix"
	"golang.zx2c4.com/wireguard/conn"
	"golang.zx2c4.com/wireguard/device"
	"golang.zx2c4.com/wireguard/tun/netstack"
)

func keys(t *testing.T) (private, public string) {
	k, err := ecdh.X25519().GenerateKey(rand.Reader)
	if err != nil {
		t.Fatal(err)
	}
	return hex.EncodeToString(k.Bytes()), hex.EncodeToString(k.PublicKey().Bytes())
}

// server is a real WireGuard server on this machine, with sites of its own at 10.66.66.1.
type server struct {
	t        *testing.T
	dev      *device.Device
	web      *netstack.Net
	settings string // for its phone
	port     int
}

func newServer(t *testing.T) *server {
	serverKey, serverPublic := keys(t)
	phoneKey, phonePublic := keys(t)
	link, web, err := netstack.CreateNetTUN([]netip.Addr{netip.MustParseAddr("10.66.66.1")}, nil, 1420)
	if err != nil {
		t.Fatal(err)
	}
	s := &server{t: t, dev: device.NewDevice(link, conn.NewDefaultBind(), device.NewLogger(device.LogLevelError, "server ")), web: web}
	t.Cleanup(s.dev.Close)
	free, _ := net.ListenPacket("udp4", "127.0.0.1:0")
	s.port = free.LocalAddr().(*net.UDPAddr).Port
	free.Close()
	if err := s.dev.IpcSet(fmt.Sprintf("private_key=%s\npublic_key=%s\nallowed_ip=172.19.0.1/32\n", serverKey, phonePublic)); err != nil {
		t.Fatal(err)
	}
	s.on()
	s.settings = fmt.Sprintf("private_key=%s\npublic_key=%s\nendpoint=127.0.0.1:%d\nallowed_ip=0.0.0.0/0\npersistent_keepalive_interval=25\n",
		phoneKey, serverPublic, s.port)
	return s
}

func (s *server) on() {
	if err := s.dev.Up(); err != nil {
		s.t.Fatal(err)
	}
	// (each time: where there is no IPv6 it forgets its port when it opens that once more)
	if err := s.dev.IpcSet(fmt.Sprintf("listen_port=%d\n", s.port)); err != nil {
		s.t.Fatal(err)
	}
}

// off is an outage. The server has forgotten the phone's keys after it, as when it was started again.
func (s *server) off() { s.dev.Down() }

// join puts WireGuard behind the phone's interface, in place of the SIM.
func (s *server) join(p *phone) *wireguard {
	mine, err := unix.FcntlInt(uintptr(p.fd), unix.F_DUPFD_CLOEXEC, 0)
	if err != nil {
		s.t.Fatal(err)
	}
	p.sim.close()
	w, err := startWireGuard(mine, 1420, "172.19.0.1/30 fd00::2/64", "10.66.66.9 10.66.66.1", s.settings, func(int) {})
	if err != nil {
		s.t.Fatal(err)
	}
	s.t.Cleanup(w.close)
	return w
}

// What the apps reach sees the server's client, not this machine.
func TestWireGuard(t *testing.T) {
	p, server := newPhone(t, anyNetwork), newServer(t)
	l, err := server.web.ListenTCP(&net.TCPAddr{Port: 80})
	if err != nil {
		t.Fatal(err)
	}
	go http.Serve(l, http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		io.WriteString(w, r.RemoteAddr)
		if r.URL.Path == "/big" {
			io.WriteString(w, strings.Repeat("0123456789", 20_000))
		}
	}))

	u, err := server.web.ListenUDP(&net.UDPAddr{Port: 53})
	if err != nil {
		t.Fatal(err)
	}
	names(t, u, "10.66.66.1")

	started := time.Now()
	w := server.join(p)
	c := http.Client{Transport: &http.Transport{Dial: p.dial}, Timeout: 10 * time.Second}
	r, err := c.Get("http://10.66.66.1/")
	if err != nil {
		t.Fatal(err)
	}
	if who, _ := io.ReadAll(r.Body); !strings.HasPrefix(string(who), "172.19.0.1:") {
		t.Fatalf("the server saw %q", who)
	}
	if d := time.Since(started); d > 3*time.Second {
		t.Fatalf("the first answer took %v", d)
	}
	var shake, sent, received int64
	fmt.Sscan(w.stats(), &shake, &sent, &received)
	if time.Now().Unix()-shake > 10 || sent == 0 || received == 0 {
		t.Fatalf("stats: %q", w.stats())
	}

	// This app's own questions go through the same tunnel, among the apps' traffic, and neither disturbs the other.
	ask := func() {
		start := time.Now()
		got, err := through(t, w, "http://which.example/", "which.example:80")
		if from, e := netip.ParseAddrPort(got); err != nil || e != nil || from.Addr().String() != "172.19.0.1" || from.Port() >= appPorts {
			t.Errorf("through the door: %q, %v", got, err)
		}
		if d := time.Since(start); d > 2*time.Second {
			t.Errorf("it took %v", d)
		}
	}
	ask() // while the apps are silent: nothing else wakes the tunnel up
	var wg sync.WaitGroup
	for range 8 {
		wg.Add(1)
		go func() {
			defer wg.Done()
			for range 20 {
				r, err := (&http.Client{Transport: &http.Transport{Dial: p.dial, DisableKeepAlives: true}, Timeout: 10 * time.Second}).Get("http://10.66.66.1/big")
				if err != nil {
					t.Error("an app: ", err)
					return
				}
				if b, err := io.ReadAll(r.Body); err != nil || !strings.HasPrefix(string(b), "172.19.0.1:") || len(b) < 200_000 {
					t.Errorf("an app got %d bytes, %v", len(b), err)
				}
			}
		}()
	}
	for range 10 {
		ask()
	}
	wg.Wait()
	if deadline := time.Now().Add(4 * time.Second); true {
		for w.apps.any.Load() && time.Now().Before(deadline) {
			time.Sleep(50 * time.Millisecond)
		}
		if w.apps.any.Load() {
			t.Error("the door left something behind")
		}
	}
	server.off()
	start := time.Now()
	if _, err := through(t, w, "http://which.example/", "10.66.66.1:80"); err == nil || time.Since(start) > askTime+time.Second {
		t.Errorf("with a silent server: %v after %v", err, time.Since(start))
	}
}

// talk is a connection of an app to a place that says the same back.
type talk struct {
	net.Conn
	from *bufio.Reader
}

func (p *phone) talk() (c talk, err error) {
	inside(p.t, p.ns, func() { c.Conn, err = net.DialTimeout("tcp", "10.66.66.1:7", time.Minute) })
	c.from = bufio.NewReader(c.Conn)
	return
}

func (c talk) say(words string) error {
	c.SetDeadline(time.Now().Add(time.Minute))
	fmt.Fprintln(c, words)
	if back, err := c.from.ReadString('\n'); back != words+"\n" {
		return fmt.Errorf("%q came back, %v", back, err)
	}
	return nil
}

func (s *server) echo() {
	l, err := s.web.ListenTCP(&net.TCPAddr{Port: 7})
	if err != nil {
		s.t.Fatal(err)
	}
	go func() {
		for {
			c, err := l.Accept()
			if err != nil {
				return
			}
			go io.Copy(c, c)
		}
	}()
}

// When a server is back, so are the apps: what they have asked meanwhile, and the connections that they were about to make,
// do not wait for as long again. TCP alone would ask the next time half a minute later.
func TestOutage(t *testing.T) {
	p, server := newPhone(t, anyNetwork), newServer(t)
	server.echo()
	w := server.join(p)
	old, err := p.talk()
	if err != nil {
		t.Fatal(err)
	}
	defer old.Close()
	if err := old.say("before"); err != nil {
		t.Fatal(err)
	}
	server.off()
	all := make(chan error)
	go func() { all <- old.say("meanwhile") }()
	go func() {
		c, err := p.talk()
		if err == nil {
			err = c.say("hello")
			c.Close()
		}
		all <- err
	}()
	time.Sleep(28 * time.Second)
	server.on()
	back := time.Now()
	for range 2 {
		if err := <-all; err != nil {
			t.Error(err)
		}
	}
	if d := time.Since(back); d > 8*time.Second { // (WireGuard itself knocks every five)
		t.Errorf("it took another %v", d)
	}
	if err := old.say("after"); err != nil {
		t.Error(err)
	}
	time.Sleep(4 * time.Second)
	if w.apps.silence.any.Load() {
		t.Error("something is still to be said again")
	}
}

// After a night's sleep the server no longer knows the keys that WireGuard believes to be a minute old.
func TestSleep(t *testing.T) {
	awake := clock
	var asleep atomic.Int64
	clock = func() time.Duration { return awake() + time.Duration(asleep.Load()) }
	t.Cleanup(func() { clock = awake })
	p, server := newPhone(t, anyNetwork), newServer(t)
	server.echo()
	server.join(p)
	c, err := p.talk()
	if err != nil {
		t.Fatal(err)
	}
	defer c.Close()
	if err := c.say("good night"); err != nil {
		t.Fatal(err)
	}
	time.Sleep(time.Second) // until nobody has anything left to say: a server that has would shake hands by itself
	server.off()
	server.on()
	asleep.Store(int64(8 * time.Hour))
	start := time.Now()
	if err := c.say("good morning"); err != nil {
		t.Fatal(err)
	}
	if d := time.Since(start); d > 2*time.Second {
		t.Fatalf("it took %v to wake up", d)
	}
}

func TestBadWireGuardSettings(t *testing.T) {
	p := newPhone(t, anyNetwork)
	mine, _ := unix.FcntlInt(uintptr(p.fd), unix.F_DUPFD_CLOEXEC, 0)
	p.sim.close()
	if _, err := startWireGuard(mine, 1420, "", "", "private_key=nonsense\n", func(int) {}); err == nil {
		t.Fatal("accepted nonsense")
	}
}
