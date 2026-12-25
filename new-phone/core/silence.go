package main

import (
	"bytes"
	"sync"
	"sync/atomic"
	"time"

	"golang.org/x/sys/unix"
	"golang.zx2c4.com/wireguard/device"
	"gvisor.dev/gvisor/pkg/tcpip/transport/udp"
)

const (
	quiet     = time.Second      // without a word from the server for this long, it may be out of reach
	outage    = 3 * time.Second  // and when a connection has waited this long for an answer, it was
	listening = 30 * time.Second // nobody waits longer for an answer by UDP
	mostSaid  = 256              // connections
)

// clock goes on while the device sleeps, which Go's own does not.
var clock = func() time.Duration {
	var t unix.Timespec
	unix.ClockGettime(unix.CLOCK_BOOTTIME, &t)
	return time.Duration(t.Nano())
}

// silence is there for when a WireGuard server has been out of reach, or the device has slept: the apps are online again
// the moment the server is.
//
// What they said meanwhile is lost. TCP says it again by itself, but waits twice as long each time: after a minute without a
// server everything would seem dead for up to another minute. So the last packet of each connection is kept, and sent again
// as soon as the server is heard.
type silence struct {
	heard, shaken atomic.Int64 // when the server was last heard, and when it last shook hands, both by clock
	renew         func()       // has WireGuard shake hands before it sends anything else
	again         func(packet []byte) bool

	mu   sync.Mutex
	said map[flow]words
	any  atomic.Bool // whether there is anything in said: mostly not, and then the packets are not even looked at
	busy atomic.Bool
}

// words is what nobody has answered on a connection.
type words struct {
	last        []byte
	since, till time.Time
}

// say is told of each packet before it is sent. Ours are not kept.
func (s *silence) say(packet []byte, ours bool) {
	now := clock()
	// WireGuard counts the age of its keys by Go's clock. After a night's sleep it would go on with one that the server has
	// long thrown away, and wonder only after 15 seconds why there is no answer.
	if shaken := s.shaken.Load(); shaken > 0 && now-time.Duration(shaken) > device.RejectAfterTime {
		s.shaken.Store(int64(now)) // (once is enough)
		s.renew()
	}
	if ours || now-time.Duration(s.heard.Load()) < quiet {
		return
	}
	f, ok := flowOf(packet)
	if !ok || f.to.Addr().IsMulticast() { // (whoever answers to a multicast does so from an address of its own)
		return
	}
	at := time.Now()
	s.mu.Lock()
	defer s.mu.Unlock()
	w, known := s.said[f]
	if !known {
		w.since = at
		if len(s.said) >= mostSaid {
			s.forget()
		}
	}
	w.last, w.till = bytes.Clone(packet), at
	s.said[f] = w
	s.any.Store(true)
}

// forget makes room, where it is needed least.
func (s *silence) forget() {
	var oldest flow
	var at time.Time
	for f, w := range s.said {
		if at.IsZero() || w.till.Before(at) {
			oldest, at = f, w.till
		}
	}
	delete(s.said, oldest)
}

// answer is told of each packet that comes for the apps.
func (s *silence) answer(packet []byte) {
	if !s.any.Load() {
		return
	}
	if f, ok := flowOf(packet); ok {
		s.mu.Lock()
		delete(s.said, flow{f.protocol, f.to, f.from})
		s.any.Store(len(s.said) > 0)
		s.mu.Unlock()
	}
}

// hear is told whenever anything comes from the server.
func (s *silence) hear(handshake bool) {
	now := clock()
	if handshake {
		s.shaken.Store(int64(now))
	}
	before := time.Duration(s.heard.Swap(int64(now)))
	if now-before < quiet || !s.any.Load() {
		return
	}
	waited := false
	s.mu.Lock()
	for _, w := range s.said {
		waited = waited || time.Since(w.since) > outage
	}
	s.mu.Unlock()
	if waited && s.busy.CompareAndSwap(false, true) {
		go s.repeat()
	}
}

// repeat sends what nobody has answered once more: as soon as WireGuard is done with the handshake that may just have been
// heard, and twice after that, since a busy device takes longer and any packet may be lost.
func (s *silence) repeat() {
	defer s.busy.Store(false)
	back := time.Now()
	for _, pause := range []time.Duration{200 * time.Millisecond, 800 * time.Millisecond, 2 * time.Second} {
		time.Sleep(pause)
		var all [][]byte
		s.mu.Lock()
		for f, w := range s.said {
			if f.protocol != uint8(udp.ProtocolNumber) || time.Since(w.till) < listening {
				all = append(all, w.last)
			}
		}
		s.mu.Unlock()
		for _, packet := range all {
			if !s.again(packet) {
				return
			}
		}
	}
	s.mu.Lock()
	for f, w := range s.said {
		if w.till.Before(back) { // whom this one was sent to is away for a reason of its own
			delete(s.said, f)
		}
	}
	s.any.Store(len(s.said) > 0)
	s.mu.Unlock()
}
