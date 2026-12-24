package main

import (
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

// A real WireGuard server on this machine: what the apps reach sees the server's client, not this machine.
func TestWireGuard(t *testing.T) {
	p := newPhone(t, anyNetwork)
	mine, err := unix.FcntlInt(uintptr(p.fd), unix.F_DUPFD_CLOEXEC, 0)
	if err != nil {
		t.Fatal(err)
	}
	p.sim.close() // the same interface, now with WireGuard behind it
	serverKey, serverPublic := keys(t)
	phoneKey, phonePublic := keys(t)
	link, web, err := netstack.CreateNetTUN([]netip.Addr{netip.MustParseAddr("10.66.66.1")}, nil, 1420)
	if err != nil {
		t.Fatal(err)
	}
	server := device.NewDevice(link, conn.NewDefaultBind(), device.NewLogger(device.LogLevelError, "server "))
	defer server.Close()
	free, _ := net.ListenPacket("udp4", "127.0.0.1:0")
	port := free.LocalAddr().(*net.UDPAddr).Port
	free.Close()
	if err := server.IpcSet(fmt.Sprintf("private_key=%s\nlisten_port=%d\npublic_key=%s\nallowed_ip=172.19.0.1/32\n",
		serverKey, port, phonePublic)); err != nil {
		t.Fatal(err)
	}
	if err := server.Up(); err != nil {
		t.Fatal(err)
	}
	l, err := web.ListenTCP(&net.TCPAddr{Port: 80})
	if err != nil {
		t.Fatal(err)
	}
	go http.Serve(l, http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		io.WriteString(w, r.RemoteAddr)
		if r.URL.Path == "/big" {
			io.WriteString(w, strings.Repeat("0123456789", 20_000))
		}
	}))

	u, err := web.ListenUDP(&net.UDPAddr{Port: 53})
	if err != nil {
		t.Fatal(err)
	}
	names(t, u, "10.66.66.1")

	started := time.Now()
	w, err := startWireGuard(mine, 1420, "172.19.0.1/30 fd00::2/64", "10.66.66.9 10.66.66.1", fmt.Sprintf(
		"private_key=%s\npublic_key=%s\nendpoint=127.0.0.1:%d\nallowed_ip=0.0.0.0/0\npersistent_keepalive_interval=25\n",
		phoneKey, serverPublic, port), func(int) {})
	if err != nil {
		t.Fatal(err)
	}
	defer w.close()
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
	server.Down()
	start := time.Now()
	if _, err := through(t, w, "http://which.example/", "10.66.66.1:80"); err == nil || time.Since(start) > askTime+time.Second {
		t.Errorf("with a silent server: %v after %v", err, time.Since(start))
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
