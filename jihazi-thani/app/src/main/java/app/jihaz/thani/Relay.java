package app.jihaz.thani;

import java.io.IOException;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.nio.ByteBuffer;
import java.nio.channels.DatagramChannel;
import java.nio.channels.SelectionKey;
import java.nio.channels.Selector;
import java.nio.channels.SocketChannel;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.Iterator;
import java.util.concurrent.ArrayBlockingQueue;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicBoolean;

/**
 * Carries the traffic of every app in the second device over one chosen network.
 *
 * The apps talk to a tun interface. This class answers them as the other end of each
 * TCP connection, opens a real socket on the chosen network, and copies the data
 * both ways. All connection state lives on one thread, so there are no locks.
 */
public final class Relay {

    /** The tun interface. read() waits for a packet; 0 means nothing came after all, -1 means closed. */
    public interface Tun {
        int read(byte[] buf) throws IOException;
        void write(byte[] buf, int len) throws IOException;
        /** Ends a waiting read at once, so that nothing has to wake up just to look around. */
        void wake();
        void close();
    }

    /** Ties a new socket to the chosen network before it connects. */
    public interface Binder {
        void tcp(SocketChannel c) throws IOException;
        void udp(DatagramChannel c) throws IOException;
    }

    static final int MTU = 1500;
    private static final int FIN = 1, SYN = 2, RST = 4, PSH = 8, ACK = 16;
    private static final int CAP = 65536, MASK = CAP - 1;
    private static final int IN_MAX = 65535;
    private static final int RTO = 400, RTO_MAX = 6400, TRIES = 12;
    private static final int UDP_MAX = 384;

    /** Address the apps use for DNS; it is swapped for the network's own server. */
    static final int DNS_IP = 0x0A4D0001; // 10.77.0.1

    volatile boolean online;
    volatile int dns = 0x08080808;
    public volatile long up, down;
    volatile int live;
    volatile String fault = "";

    private final Tun tun;
    private final Binder binder;
    private Selector sel;
    private volatile boolean run = true;
    private volatile boolean resetAll;
    private final AtomicBoolean asleep = new AtomicBoolean();
    private final ArrayBlockingQueue<Packet> spare = new ArrayBlockingQueue<Packet>(512);
    private final ArrayBlockingQueue<Packet> inbox = new ArrayBlockingQueue<Packet>(512);

    private final HashMap<Long, Tcp> tcps = new HashMap<Long, Tcp>();
    private final HashMap<Integer, Udp> udps = new HashMap<Integer, Udp>();
    private final ArrayList<Tcp> dirty = new ArrayList<Tcp>();
    private final ArrayDeque<byte[]> pool = new ArrayDeque<byte[]>();
    private final byte[] pkt = new byte[66000];
    private final ByteBuffer big = ByteBuffer.allocate(65536);
    private long now;
    private int ipId = 1;
    private int iss = 0x1f3a5c77;
    private int appIp;
    private boolean timers;

    private static final class Packet {
        final byte[] b = new byte[MTU + 4];
        int n;
    }

    private static final class Tcp {
        long key;
        int srv, real, appPort, srvPort;
        SocketChannel ch;
        SelectionKey sk;
        int irs, rcv;              // from the app
        int una, nxt, max;         // to the app
        int mss, wnd;
        byte[] out;                // server data the app has not acknowledged yet (ring)
        int outPos, outLen;
        byte[] in;                 // app data the server has not taken yet (ring)
        int inPos, inLen;
        int[] far;                 // ranges that arrived ahead of a missing piece
        int farN;
        boolean sack;
        boolean synSent, open, appFin, shut, eof, finSent, finAcked;
        boolean ackDue, queued;
        int dup, rto, tries, recover, lastWnd;
        boolean recovering;
        long timer, last, done;
    }

    private static final class Udp {
        int port;
        DatagramChannel ch;
        long last;
        boolean dns;
    }

    Relay(Tun tun, Binder binder) {
        this.tun = tun;
        this.binder = binder;
    }

    void start() throws IOException {
        sel = Selector.open();
        for (int i = 0; i < 512; i++) spare.add(new Packet());
        Thread w = new Thread(new Job(this, true), "relay");
        Thread r = new Thread(new Job(this, false), "tun");
        w.start();
        r.start();
    }

    void stop() {
        run = false;
        Selector s = sel;
        if (s != null) s.wakeup();
        tun.wake();
    }

    /** Drops every open connection, for example after the network changed. */
    void reset() {
        resetAll = true;
        Selector s = sel;
        if (s != null) s.wakeup();
    }

    private static final class Job implements Runnable {
        final Relay r;
        final boolean work;
        Job(Relay r, boolean work) { this.r = r; this.work = work; }
        public void run() {
            if (work) r.work(); else r.pump();
        }
    }

    // ---------------------------------------------------------------- tun reader

    private void pump() {
        try {
            while (run) {
                Packet p = spare.poll(500, TimeUnit.MILLISECONDS);
                if (p == null) continue;
                int n = tun.read(p.b);
                if (n > 0) {
                    p.n = n;
                    inbox.add(p);
                    if (asleep.getAndSet(false)) sel.wakeup();
                } else {
                    spare.add(p);
                    if (n < 0) break;
                }
            }
        } catch (InterruptedException e) {
            fault = "reader stopped";
        } catch (IOException e) {
            if (run) fault = String.valueOf(e.getMessage());
        } finally {
            run = false;
            sel.wakeup();
            tun.close();
        }
    }

    // ---------------------------------------------------------------- main loop

    private void work() {
        long sweep = 0;
        try {
            while (run) {
                now = System.nanoTime() / 1000000L;
                if (resetAll) {
                    resetAll = false;
                    dropAll();
                }
                int k = 0;
                Packet p;
                while (k++ < 256 && (p = inbox.poll()) != null) {
                    try {
                        packet(p.b, p.n);
                    } catch (RuntimeException e) {
                        fault = String.valueOf(e);
                    }
                    spare.add(p);
                }
                flush();
                if (now >= sweep) {
                    sweep = now + 100;
                    timers = tick();
                    flush();
                    live = tcps.size();
                }
                asleep.set(true);
                int ready;
                if (!inbox.isEmpty()) ready = sel.selectNow();
                else ready = sel.select(timers ? 100L : tcps.isEmpty() && udps.isEmpty() ? 20000L : 1000L);
                asleep.set(false);
                if (ready == 0) continue;
                now = System.nanoTime() / 1000000L;
                Iterator<SelectionKey> it = sel.selectedKeys().iterator();
                while (it.hasNext()) {
                    SelectionKey sk = it.next();
                    it.remove();
                    if (!sk.isValid()) continue;
                    Object o = sk.attachment();
                    try {
                        if (o instanceof Tcp) event((Tcp) o, sk);
                        else if (o instanceof Udp) receive((Udp) o);
                    } catch (RuntimeException e) {
                        fault = String.valueOf(e);
                        if (o instanceof Tcp) abort((Tcp) o);
                    }
                }
                flush();
            }
        } catch (IOException e) {
            fault = String.valueOf(e.getMessage());
        } finally {
            run = false;
            tun.wake();
            dropAll();
            try {
                sel.close();
            } catch (IOException e) {
                fault = String.valueOf(e.getMessage());
            }
        }
    }

    private void dropAll() {
        ArrayList<Tcp> l = new ArrayList<Tcp>(tcps.values());
        for (int i = 0; i < l.size(); i++) {
            Tcp c = l.get(i);
            if (c.done == 0) abort(c);
        }
        tcps.clear();
        ArrayList<Udp> u = new ArrayList<Udp>(udps.values());
        for (int i = 0; i < u.size(); i++) close(u.get(i));
        udps.clear();
    }

    /** Retransmissions and clean-up. Returns true while something is still waiting. */
    private boolean tick() {
        boolean waiting = false;
        ArrayList<Tcp> gone = null;
        for (Tcp c : tcps.values()) {
            if (c.done != 0) {
                if (now - c.done > 8000) {
                    if (gone == null) gone = new ArrayList<Tcp>();
                    gone.add(c);
                }
                continue;
            }
            if (now - c.last > 7200000L) {
                if (gone == null) gone = new ArrayList<Tcp>();
                gone.add(c);
                continue;
            }
            if (c.timer == 0) continue;
            waiting = true;
            if (now < c.timer) continue;
            if (c.wnd != 0 || !c.open) c.tries++;
            if (c.tries > TRIES) {
                if (gone == null) gone = new ArrayList<Tcp>();
                gone.add(c);
                continue;
            }
            c.rto = Math.min(c.rto * 2, RTO_MAX);
            c.timer = now + c.rto;
            resend(c);
        }
        if (gone != null) {
            for (int i = 0; i < gone.size(); i++) {
                Tcp c = gone.get(i);
                if (c.done == 0) abort(c);
                tcps.remove(Long.valueOf(c.key));
            }
        }
        Iterator<Udp> it = udps.values().iterator();
        while (it.hasNext()) {
            Udp u = it.next();
            if (now - u.last > (u.dns ? 12000L : 150000L)) {
                close(u);
                it.remove();
            }
        }
        return waiting;
    }

    // ---------------------------------------------------------------- packets from the apps

    private void packet(byte[] p, int n) {
        if (n < 20 || (p[0] & 0xf0) != 0x40) return;
        int ihl = (p[0] & 15) * 4;
        int total = u16(p, 2);
        if (ihl < 20 || total > n || total < ihl) return;
        if ((u16(p, 6) & 0x3fff) != 0) return;          // fragment
        int src = i32(p, 12), dst = i32(p, 16);
        appIp = src;
        int proto = p[9] & 0xff;
        if (proto == 6 && total >= ihl + 20) tcp(p, ihl, total, dst);
        else if (proto == 17 && total >= ihl + 8) udp(p, ihl, total, dst);
    }

    private static boolean unicast(int ip) {
        int top = ip >>> 24;
        return top != 0 && top != 127 && top < 224;
    }

    private void tcp(byte[] p, int ihl, int total, int dst) {
        int sp = u16(p, ihl), dp = u16(p, ihl + 2);
        int seq = i32(p, ihl + 4), ack = i32(p, ihl + 8);
        int off = (p[ihl + 12] & 0xf0) >> 2;
        int fl = p[ihl + 13] & 0x3f;
        int win = u16(p, ihl + 14);
        int at = ihl + off;
        int len = total - at;
        if (off < 20 || len < 0) return;
        Long key = Long.valueOf(((long) dst << 32) | ((long) sp << 16) | dp);
        Tcp c = tcps.get(key);

        if ((fl & RST) != 0) {
            if (c != null) drop(c, true);
            return;
        }
        if ((fl & (SYN | ACK)) == SYN) {
            if (c != null) {
                if (c.done == 0 && c.irs == seq) {
                    if (c.synSent && !c.open) synAck(c);
                    return;
                }
                drop(c, true);
            }
            open(p, ihl + 20, at, key.longValue(), dst, sp, dp, seq, win);
            return;
        }
        if (c == null || (c.done != 0 && len > 0)) {
            if (c != null) tcps.remove(key);
            refuse(dst, sp, dp, (fl & ACK) != 0 ? ack : 0, seq + len + (fl & FIN), (fl & ACK) != 0);
            return;
        }
        if ((fl & ACK) == 0) return;
        if (c.done != 0) {                               // late copy of the last packets
            if ((fl & FIN) != 0) segment(c, c.nxt, 0, 0, ACK);
            return;
        }
        if (!c.synSent) return;
        c.last = now;

        int acked = ack - c.una;
        if (acked > 0 && ack - c.max <= 0) {
            c.una = ack;
            if (c.nxt - c.una < 0) c.nxt = c.una;
            int data = acked;
            if (!c.open) {
                c.open = true;
                data--;
            }
            if (data > c.outLen) {
                c.finAcked = true;
                data = c.outLen;
            }
            if (data > 0) {
                c.outPos = (c.outPos + data) & MASK;
                c.outLen -= data;
                if (c.outLen == 0) {
                    give(c.out);
                    c.out = null;
                    c.outPos = 0;
                }
            }
            c.dup = 0;
            c.tries = 0;
            c.rto = RTO;
            c.timer = 0;
            if (c.una != c.max) arm(c);
            c.wnd = win;
            if (c.recovering) {
                if (c.una - c.recover >= 0) c.recovering = false;
                else resend(c);
            }
        } else {
            if (acked == 0 && len == 0 && (fl & FIN) == 0 && win == c.wnd && c.max != c.una) {
                if (++c.dup == 3 && !c.recovering) {
                    c.recovering = true;
                    c.recover = c.max;
                    resend(c);
                }
            }
            if (win != c.wnd && win != 0) c.tries = 0;
            c.wnd = win;
        }

        if (len > 0) {
            int skip = c.rcv - seq;                      // above zero: we have this part already
            if (skip < 0 && !c.appFin) {
                keep(c, p, at, seq, len);
                segment(c, c.nxt, 0, 0, ACK);            // a gap: ask for the missing piece at once
            } else {
                int n = Math.min(len - skip, IN_MAX - c.inLen);
                if (n > 0 && !c.appFin && !take(c, p, at + skip, n)) return;
                c.ackDue = true;
            }
        } else if (seq != c.rcv) {
            c.ackDue = true;
        }
        if ((fl & FIN) != 0) {
            if (!c.appFin && seq + len == c.rcv) {
                c.rcv++;
                c.appFin = true;
                if (!half(c)) return;
            }
            c.ackDue = true;
        }
        mark(c);
    }

    private void open(byte[] p, int opt, int end, long key, int dst, int sp, int dp, int seq, int win) {
        if (!unicast(dst) || !online) return;
        int mss = 536;
        boolean sack = false;
        while (opt < end) {
            int kind = p[opt] & 0xff;
            if (kind == 0) break;
            if (kind == 1) {
                opt++;
                continue;
            }
            if (opt + 1 >= end) break;
            int size = p[opt + 1] & 0xff;
            if (size < 2) break;
            if (kind == 2 && size == 4 && opt + 3 < end) mss = u16(p, opt + 2);
            if (kind == 4) sack = true;
            opt += size;
        }
        Tcp c = new Tcp();
        c.key = key;
        c.srv = dst;
        c.real = dst == DNS_IP ? dns : dst;
        c.appPort = sp;
        c.srvPort = dp;
        c.irs = seq;
        c.rcv = seq + 1;
        iss += 0x01000193 + (int) (now & 0xffff);
        c.una = iss;
        c.nxt = iss;
        c.max = iss;
        c.mss = Math.max(64, Math.min(mss, MTU - 40));
        c.wnd = win;
        c.sack = sack;
        c.rto = RTO;
        c.last = now;
        try {
            c.ch = SocketChannel.open();
            c.ch.configureBlocking(false);
            binder.tcp(c.ch);
            c.ch.socket().setTcpNoDelay(true);
            c.ch.socket().setKeepAlive(true);
            boolean ready = c.ch.connect(new InetSocketAddress(addr(c.real), dp));
            c.sk = c.ch.register(sel, ready ? 0 : SelectionKey.OP_CONNECT, c);
            tcps.put(Long.valueOf(key), c);
            if (ready) synAck(c);
        } catch (IOException e) {
            shut(c);
            refuse(dst, sp, dp, 0, seq + 1, false);
        } catch (RuntimeException e) {
            shut(c);
            refuse(dst, sp, dp, 0, seq + 1, false);
        }
    }

    private void synAck(Tcp c) {
        c.synSent = true;
        c.nxt = c.una + 1;
        c.max = c.nxt;
        arm(c);
        segment(c, c.una, 0, 0, SYN | ACK);
    }

    /** Hands the next app data to the server, keeping what does not fit. False if the link is gone. */
    private boolean take(Tcp c, byte[] p, int at, int n) {
        up += n;
        c.rcv += n;
        if (c.inLen == 0 && c.farN == 0) {
            try {
                int w = c.ch.write(ByteBuffer.wrap(p, at, n));
                at += w;
                n -= w;
            } catch (IOException e) {
                abort(c);
                return false;
            }
            if (n == 0) return true;
        }
        store(c, c.inLen, p, at, n);
        c.inLen += n;
        int i = 0;
        while (i < c.farN) {                              // the gap may be closed now
            if (c.far[2 * i] - c.rcv > 0) {
                i++;
                continue;
            }
            int more = c.far[2 * i + 1] - c.rcv;
            if (more > 0) {
                c.rcv += more;
                c.inLen += more;
                up += more;
            }
            unlist(c, i);
            i = 0;
        }
        try {
            drain(c);
        } catch (IOException e) {
            abort(c);
            return false;
        }
        return true;
    }

    /** Keeps data that arrived early, so only the missing piece has to be sent again. */
    private void keep(Tcp c, byte[] p, int at, int seq, int len) {
        int gap = seq - c.rcv;
        if (gap + len > IN_MAX - c.inLen) return;
        if (c.far == null) c.far = new int[8];
        int from = seq, to = seq + len;
        int i = 0;
        while (i < c.farN) {
            if (from - c.far[2 * i + 1] <= 0 && c.far[2 * i] - to <= 0) {
                if (c.far[2 * i] - from < 0) from = c.far[2 * i];
                if (c.far[2 * i + 1] - to > 0) to = c.far[2 * i + 1];
                unlist(c, i);
            } else {
                i++;
            }
        }
        if (c.farN == 4) return;
        store(c, c.inLen + gap, p, at, len);
        System.arraycopy(c.far, 0, c.far, 2, 2 * c.farN);
        c.far[0] = from;
        c.far[1] = to;
        c.farN++;
    }

    private static void unlist(Tcp c, int i) {
        c.farN--;
        System.arraycopy(c.far, 2 * i + 2, c.far, 2 * i, 2 * (c.farN - i));
    }

    private void store(Tcp c, int offset, byte[] p, int at, int n) {
        if (c.in == null) {
            c.in = grab();
            c.inPos = 0;
        }
        int tail = (c.inPos + offset) & MASK;
        int first = Math.min(n, CAP - tail);
        System.arraycopy(p, at, c.in, tail, first);
        if (n > first) System.arraycopy(p, at + first, c.in, 0, n - first);
    }

    private void drain(Tcp c) throws IOException {
        while (c.inLen > 0) {
            int first = Math.min(c.inLen, CAP - c.inPos);
            int w = c.ch.write(ByteBuffer.wrap(c.in, c.inPos, first));
            if (w <= 0) break;
            c.inPos = (c.inPos + w) & MASK;
            c.inLen -= w;
        }
        if (c.inLen == 0 && c.farN == 0) {
            give(c.in);
            c.in = null;
        }
    }

    /** The app finished sending: pass that on once everything it sent has been written. */
    private boolean half(Tcp c) {
        if (!c.appFin || c.shut || c.inLen > 0) return true;
        c.shut = true;
        try {
            c.ch.socket().shutdownOutput();
        } catch (IOException e) {
            abort(c);
            return false;
        }
        return true;
    }

    // ---------------------------------------------------------------- events from the servers

    private void event(Tcp c, SelectionKey sk) {
        if (c.done != 0) return;
        try {
            int ops = sk.readyOps();
            if ((ops & SelectionKey.OP_CONNECT) != 0) {
                if (!c.ch.finishConnect()) return;
                sk.interestOps(0);
                c.last = now;
                synAck(c);
                return;
            }
            if ((ops & SelectionKey.OP_WRITE) != 0) {
                drain(c);
                if (c.inLen == 0 && !half(c)) return;
                if (c.lastWnd < IN_MAX / 2 && IN_MAX - c.inLen >= IN_MAX / 2) c.ackDue = true;
                c.last = now;
            }
            if ((ops & SelectionKey.OP_READ) != 0) {
                fill(c);
                c.last = now;
            }
            mark(c);
        } catch (IOException e) {
            if (c.synSent) abort(c);
            else {
                drop(c, true);
                refuse(c.srv, c.appPort, c.srvPort, 0, c.rcv, false);
            }
        }
    }

    private void fill(Tcp c) throws IOException {
        for (int i = 0; i < 2; i++) {
            int free = CAP - c.outLen;
            if (free == 0 || c.eof) return;
            if (c.out == null) {
                c.out = grab();
                c.outPos = 0;
            }
            int tail = (c.outPos + c.outLen) & MASK;
            int n = c.ch.read(ByteBuffer.wrap(c.out, tail, Math.min(free, CAP - tail)));
            if (n < 0) {
                c.eof = true;
                return;
            }
            if (n == 0) return;
            c.outLen += n;
            down += n;
            if (tail + n < CAP) return;
        }
    }

    // ---------------------------------------------------------------- packets to the apps

    private void mark(Tcp c) {
        if (c.queued) return;
        c.queued = true;
        dirty.add(c);
    }

    private void flush() {
        for (int i = 0; i < dirty.size(); i++) {
            Tcp c = dirty.get(i);
            c.queued = false;
            if (c.done != 0 || c.ch == null) continue;
            push(c);
            if (c.ackDue) segment(c, c.nxt, 0, 0, ACK);
            if (c.finAcked && c.appFin && c.inLen == 0) {
                finish(c);
                continue;
            }
            interest(c);
        }
        dirty.clear();
    }

    private void push(Tcp c) {
        if (!c.open) return;
        while (true) {
            int sent = c.nxt - c.una;
            int left = c.outLen - sent;
            int room = c.wnd - sent;
            if (left <= 0 || room <= 0) break;
            int n = Math.min(Math.min(left, room), c.mss);
            if (n < c.mss && n < left && sent > 0) break;
            segment(c, c.nxt, sent, n, n == left ? PSH | ACK : ACK);
            c.nxt += n;
            if (c.nxt - c.max > 0) c.max = c.nxt;
            if (c.timer == 0) arm(c);
        }
        if (c.eof && !c.finSent && c.nxt - c.una == c.outLen) {
            segment(c, c.nxt, 0, 0, FIN | ACK);
            c.finSent = true;
            c.nxt++;
            c.max = c.nxt;
            if (c.timer == 0) arm(c);
        }
        if (c.timer == 0 && c.outLen > 0) arm(c);   // closed window: probe later
    }

    /** Sends again the first piece the app has not acknowledged. */
    private void resend(Tcp c) {
        if (!c.open) {
            segment(c, c.una, 0, 0, SYN | ACK);
            return;
        }
        if (c.outLen > 0) {
            int n = Math.min(c.outLen, c.mss);
            if (c.una == c.max) n = Math.min(n, Math.max(1, c.wnd));
            else n = Math.min(n, Math.max(1, Math.min(c.max - c.una, c.outLen)));
            segment(c, c.una, 0, n, PSH | ACK);
            if (c.una + n - c.nxt > 0) c.nxt = c.una + n;
            if (c.nxt - c.max > 0) c.max = c.nxt;
            if (!c.recovering && c.max - c.una > n) {
                c.recovering = true;
                c.recover = c.max;
            }
        } else if (c.finSent && !c.finAcked) {
            segment(c, c.una, 0, 0, FIN | ACK);
        }
    }

    private void arm(Tcp c) {
        c.timer = now + c.rto;
        timers = true;
    }

    private void interest(Tcp c) {
        if (c.sk == null || !c.sk.isValid() || !c.synSent) return;
        int ops = 0;
        if (c.open && !c.eof && CAP - c.outLen >= 8192) ops |= SelectionKey.OP_READ;
        if (c.inLen > 0) ops |= SelectionKey.OP_WRITE;
        if (c.sk.interestOps() != ops) c.sk.interestOps(ops);
    }

    private void segment(Tcp c, int seq, int from, int n, int flags) {
        int head = 20;
        if ((flags & SYN) != 0) head = c.sack ? 28 : 24;
        else if (c.farN > 0 && c.sack && n == 0 && flags == ACK) head = 24 + 8 * c.farN;
        byte[] b = pkt;
        int total = 20 + head + n;
        ip(total, 6, c.srv);
        p16(b, 20, c.srvPort);
        p16(b, 22, c.appPort);
        p32(b, 24, seq);
        p32(b, 28, c.rcv);
        b[32] = (byte) (head << 2);
        b[33] = (byte) flags;
        int w = IN_MAX - c.inLen;
        c.lastWnd = w;
        p16(b, 34, w);
        p32(b, 36, 0);
        if ((flags & SYN) != 0) {
            b[40] = 2;
            b[41] = 4;
            p16(b, 42, MTU - 40);
            if (c.sack) p32(b, 44, 0x01010402);
        } else if (head > 20) {
            p32(b, 40, 0x01010500 | (2 + 8 * c.farN));
            for (int i = 0; i < 2 * c.farN; i++) p32(b, 44 + 4 * i, c.far[i]);
        }
        if (n > 0) {
            int pos = (c.outPos + from) & MASK;
            int first = Math.min(n, CAP - pos);
            System.arraycopy(c.out, pos, b, 20 + head, first);
            if (n > first) System.arraycopy(c.out, 0, b, 20 + head + first, n - first);
        }
        p16(b, 36, sum(b, 20, head + n, pseudo(c.srv, 6, head + n)));
        c.ackDue = false;
        send(total);
    }

    private void refuse(int srv, int appPort, int srvPort, int seq, int ack, boolean plain) {
        byte[] b = pkt;
        ip(40, 6, srv);
        p16(b, 20, srvPort);
        p16(b, 22, appPort);
        p32(b, 24, seq);
        p32(b, 28, plain ? 0 : ack);
        b[32] = 20 << 2;
        b[33] = (byte) (plain ? RST : RST | ACK);
        p16(b, 34, 0);
        p32(b, 36, 0);
        p16(b, 36, sum(b, 20, 20, pseudo(srv, 6, 20)));
        send(40);
    }

    private void ip(int total, int proto, int src) {
        byte[] b = pkt;
        b[0] = 0x45;
        b[1] = 0;
        p16(b, 2, total);
        p16(b, 4, ipId++ & 0xffff);
        p16(b, 6, total > MTU ? 0 : 0x4000);
        b[8] = 64;
        b[9] = (byte) proto;
        p16(b, 10, 0);
        p32(b, 12, src);
        p32(b, 16, appIp);
        p16(b, 10, sum(b, 0, 20, 0));
    }

    private void send(int total) {
        try {
            tun.write(pkt, total);
        } catch (IOException e) {
            fault = String.valueOf(e.getMessage());
        }
    }

    // ---------------------------------------------------------------- udp

    private void udp(byte[] p, int ihl, int total, int dst) {
        if (!unicast(dst) || !online) return;
        int sp = u16(p, ihl), dp = u16(p, ihl + 2);
        int at = ihl + 8;
        Integer key = Integer.valueOf(sp);
        Udp u = udps.get(key);
        try {
            if (u == null) {
                if (udps.size() >= UDP_MAX) evict();
                u = new Udp();
                u.port = sp;
                u.dns = true;
                u.ch = DatagramChannel.open();
                u.ch.configureBlocking(false);
                binder.udp(u.ch);
                u.ch.socket().bind(null);
                u.ch.register(sel, SelectionKey.OP_READ, u);
                udps.put(key, u);
            }
            if (dst != DNS_IP) u.dns = false;
            u.last = now;
            u.ch.send(ByteBuffer.wrap(p, at, total - at),
                    new InetSocketAddress(addr(dst == DNS_IP ? dns : dst), dp));
            up += total - at;
        } catch (IOException e) {
            if (u != null) {
                close(u);
                udps.remove(key);
            }
        } catch (RuntimeException e) {
            if (u != null) {
                close(u);
                udps.remove(key);
            }
        }
    }

    private void receive(Udp u) {
        for (int i = 0; i < 64; i++) {
            InetSocketAddress from;
            big.clear();
            try {
                from = (InetSocketAddress) u.ch.receive(big);
            } catch (IOException e) {
                close(u);
                udps.remove(Integer.valueOf(u.port));
                return;
            }
            if (from == null) return;
            byte[] a = from.getAddress().getAddress();
            if (a.length != 4) continue;
            int src = i32(a, 0);
            if (src == dns && from.getPort() == 53 && u.dns) src = DNS_IP;
            int n = Math.min(big.position(), 65000);
            byte[] b = pkt;
            System.arraycopy(big.array(), 0, b, 28, n);
            ip(28 + n, 17, src);
            p16(b, 20, from.getPort());
            p16(b, 22, u.port);
            p16(b, 24, 8 + n);
            p16(b, 26, 0);
            int s = sum(b, 20, 8 + n, pseudo(src, 17, 8 + n));
            p16(b, 26, s == 0 ? 0xffff : s);
            send(28 + n);
            u.last = now;
            down += n;
        }
    }

    private void evict() {
        Udp old = null;
        for (Udp u : udps.values()) {
            if (old == null || u.last < old.last) old = u;
        }
        if (old != null) {
            close(old);
            udps.remove(Integer.valueOf(old.port));
        }
    }

    private void close(Udp u) {
        try {
            if (u.ch != null) u.ch.close();
        } catch (IOException e) {
            fault = String.valueOf(e.getMessage());
        }
    }

    // ---------------------------------------------------------------- closing tcp

    /** Both sides are finished; stay a few seconds to answer late packets. */
    private void finish(Tcp c) {
        shut(c);
        c.done = now;
    }

    /** Tells the app the connection is lost. */
    private void abort(Tcp c) {
        if (c.done != 0) return;
        refuse(c.srv, c.appPort, c.srvPort, c.nxt, c.rcv, false);
        drop(c, true);
    }

    private void drop(Tcp c, boolean forget) {
        shut(c);
        c.done = now;
        if (forget) tcps.remove(Long.valueOf(c.key));
    }

    private void shut(Tcp c) {
        try {
            if (c.ch != null) c.ch.close();
        } catch (IOException e) {
            fault = String.valueOf(e.getMessage());
        }
        if (c.out != null) give(c.out);
        if (c.in != null) give(c.in);
        c.out = null;
        c.in = null;
        c.outLen = 0;
        c.inLen = 0;
        c.farN = 0;
        c.timer = 0;
    }

    // ---------------------------------------------------------------- small helpers

    private byte[] grab() {
        byte[] b = pool.poll();
        return b != null ? b : new byte[CAP];
    }

    private void give(byte[] b) {
        if (b != null && pool.size() < 32) pool.add(b);
    }

    private int pseudo(int srv, int proto, int len) {
        return (srv >>> 16) + (srv & 0xffff) + (appIp >>> 16) + (appIp & 0xffff) + proto + len;
    }

    static int sum(byte[] b, int at, int n, int s) {
        int end = at + (n & ~1);
        for (int i = at; i < end; i += 2) s += ((b[i] & 0xff) << 8) | (b[i + 1] & 0xff);
        if ((n & 1) != 0) s += (b[end] & 0xff) << 8;
        while ((s >>> 16) != 0) s = (s & 0xffff) + (s >>> 16);
        return ~s & 0xffff;
    }

    static InetAddress addr(int ip) throws IOException {
        byte[] a = new byte[4];
        p32(a, 0, ip);
        return InetAddress.getByAddress(a);
    }

    static int u16(byte[] b, int i) {
        return ((b[i] & 0xff) << 8) | (b[i + 1] & 0xff);
    }

    static int i32(byte[] b, int i) {
        return ((b[i] & 0xff) << 24) | ((b[i + 1] & 0xff) << 16) | ((b[i + 2] & 0xff) << 8) | (b[i + 3] & 0xff);
    }

    static void p16(byte[] b, int i, int v) {
        b[i] = (byte) (v >> 8);
        b[i + 1] = (byte) v;
    }

    static void p32(byte[] b, int i, int v) {
        b[i] = (byte) (v >> 24);
        b[i + 1] = (byte) (v >> 16);
        b[i + 2] = (byte) (v >> 8);
        b[i + 3] = (byte) v;
    }
}
