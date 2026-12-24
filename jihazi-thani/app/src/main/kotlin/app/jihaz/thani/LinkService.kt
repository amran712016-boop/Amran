package app.jihaz.thani

import android.app.Notification
import android.app.NotificationManager
import android.app.PendingIntent
import android.content.Context
import android.content.Intent
import android.content.SharedPreferences
import android.graphics.drawable.Icon
import android.net.ConnectivityManager
import android.net.LinkProperties
import android.net.MacAddress
import android.net.Network
import android.net.NetworkCapabilities
import android.net.NetworkRequest
import android.net.VpnService
import android.net.wifi.WifiNetworkSpecifier
import android.os.Build
import android.os.Handler
import android.os.Looper
import android.os.ParcelFileDescriptor
import android.system.ErrnoException
import android.system.Os
import android.system.OsConstants
import android.system.StructPollfd
import androidx.annotation.RequiresApi
import app.jihaz.thani.Link.Phase
import java.io.FileDescriptor
import java.io.IOException
import java.nio.channels.DatagramChannel
import java.nio.channels.SocketChannel

/**
 * Gives the second device its own connection.
 *
 * It asks Android for a separate network (a second Wi-Fi link, or the SIM), captures the traffic of every app
 * in the second device, and lets the relay carry it over that network only.
 */
class LinkService : VpnService() {
    companion object {
        const val START = "start"
        const val STOP = "stop"
        const val APPS = "apps"
        private const val NOTE = 7
    }

    private val ui = Handler(Looper.getMainLooper())
    private lateinit var cm: ConnectivityManager
    private var watch: Watch? = null
    private var round = 0
    private var again = 0
    private var server = 0x08080808
    private val now get() = Link.state.value

    override fun onCreate() {
        super.onCreate()
        cm = Net.cm(this)
    }

    override fun onStartCommand(i: Intent?, flags: Int, id: Int): Int {
        try {
            startForeground(NOTE, note("جارٍ فتح اتصال مستقل"))
        } catch (e: Throwable) {                    // Android may refuse this while the app is in the background
            Crash.note(this, "foreground", e)
            quit(Phase.OFF)
            return START_NOT_STICKY
        }
        when (i?.action) {
            START -> {
                again = 0
                ask()
            }
            STOP -> {
                Space.prefs(this).edit().putBoolean("wanted", Link.mode(this) == Link.SAME && Link.wanted(this)).apply()
                quit(Phase.OFF)
                return START_NOT_STICKY
            }
            APPS -> if (now.phase == Phase.ON && now.network != null) retune() else if (Link.relay == null && now.phase != Phase.WAIT) quit(now.phase, now.why)
            // Started by Android itself: after a restart, or because the space keeps its internet to this app.
            else -> if (watch == null) {
                if (!Link.wanted(this) || Link.mode(this) !in setOf(Link.WIFI, Link.CELL)) {
                    quit(Phase.OFF)
                    return START_NOT_STICKY
                }
                again = 0
                ask()
            }
        }
        return START_STICKY
    }

    override fun onRevoke() = quit(Phase.FAIL, "revoked")

    override fun onDestroy() {
        release()
        end()
        if (now.phase != Phase.FAIL && now.mode != Link.SAME) Link.put(Link.State())
        super.onDestroy()
    }

    // ------------------------------------------------------------ asking for a network

    private fun ask() {
        release()
        val mode = Link.mode(this)
        val before = if (now.phase == Phase.ON || now.phase == Phase.LOST) now.before else Net.phone(this)
        try {
            val r = NetworkRequest.Builder()
            if (mode == Link.CELL) {
                r.addTransportType(NetworkCapabilities.TRANSPORT_CELLULAR)
                r.addCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET)
            } else if (mode == Link.WIFI && Build.VERSION.SDK_INT >= 29) {
                r.addTransportType(NetworkCapabilities.TRANSPORT_WIFI)
                r.removeCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET)
                r.setNetworkSpecifier(wifi(Space.prefs(this)))
            } else {
                quit(Phase.FAIL, "choose")
                return
            }
            if (Link.relay == null) set(Link.State(Phase.WAIT, mode, before = before))
            else Link.put(now.copy(mode = mode, before = before))
            val w = Watch(++round)
            watch = w
            // Without mobile data Android would let us wait forever; a Wi-Fi question needs time for the person to answer.
            cm.requestNetwork(r.build(), w, ui, if (mode == Link.CELL) 20_000 else 150_000)
        } catch (e: Throwable) {
            Crash.note(this, "request $mode", e)
            quit(Phase.FAIL, "request")
        }
    }

    @RequiresApi(29)
    private fun wifi(p: SharedPreferences): WifiNetworkSpecifier {
        val w = WifiNetworkSpecifier.Builder()
        w.setSsid(p.getString("ssid", "") ?: "")
        val at = p.getString("bssid", "") ?: ""
        if (at.isNotEmpty()) w.setBssid(MacAddress.fromString(at))
        val pass = p.getString("pass", "") ?: ""
        if (pass.isNotEmpty()) {
            if (p.getString("sec", "") == "wpa3") w.setWpa3Passphrase(pass) else w.setWpa2Passphrase(pass)
        }
        return w.build()
    }

    private fun release() {
        round++
        ui.removeCallbacksAndMessages(null)
        val w = watch ?: return
        watch = null
        try {
            cm.unregisterNetworkCallback(w)
        } catch (e: Throwable) {
            Crash.note(this, "release", e)
        }
    }

    private inner class Watch(private val mine: Int) : ConnectivityManager.NetworkCallback() {
        override fun onLinkPropertiesChanged(n: Network, p: LinkProperties) {
            if (mine == round) up(n, p)
        }

        override fun onLost(n: Network) {
            if (mine == round) lost(n)
        }

        override fun onUnavailable() {
            if (mine == round) none()
        }
    }

    // ------------------------------------------------------------ the network came, went, or never came

    private fun up(n: Network, p: LinkProperties) {
        val mode = now.mode
        val side = Net.side(if (mode == Link.CELL) Side.Kind.CELL else Side.Kind.WIFI, p)
        if (side.ip.isEmpty() || (mode == Link.WIFI && ':' in side.ip)) return
        val same = n == now.network && side.ip == now.side.ip && now.phase == Phase.ON
        val was = now
        again = 0
        try {
            cm.bindProcessToNetwork(n)
            net = n
            var r = Link.relay
            if (r == null && Link.tunnel(this)) {
                r = tunnel(n)
                if (r == null) {
                    quit(Phase.FAIL, "vpn")
                    return
                }
                Link.relay = r
            } else if (r != null && !same) {
                r.reset()
                setUnderlyingNetworks(arrayOf(n))
            }
            server = dns(p)
            if (r != null) {
                r.dns = server
                r.online = true
            }
            set(Link.State(Phase.ON, mode, side = side, before = was.before, network = n))
        } catch (e: Throwable) {
            Crash.note(this, "tunnel", e)
            quit(Phase.FAIL, "vpn")
        }
    }

    /** The list of chosen apps changed: rebuild the tunnel on the same network. */
    private fun retune() {
        val n = now.network ?: return
        val old = Link.relay
        Link.relay = null
        if (old != null) {
            old.online = false
            old.stop()
        }
        try {
            if (Link.tunnel(this)) {
                val r = tunnel(n)
                if (r == null) {
                    quit(Phase.FAIL, "vpn")
                    return
                }
                r.dns = server
                Link.relay = r
                r.online = true
            }
            set(now)
        } catch (e: Throwable) {
            Crash.note(this, "retune", e)
            quit(Phase.FAIL, "vpn")
        }
    }

    private fun tunnel(n: Network): Relay? {
        val b = Builder()
        b.setSession("جهازي الثاني")
        b.setMtu(Relay.MTU)
        b.addAddress("10.77.0.2", 30)
        b.addRoute("0.0.0.0", 0)
        b.addDnsServer("10.77.0.1")
        if (Space.inside(this)) b.addDisallowedApplication(packageName)
        else for (p in Space.picks(this)) {
            try {
                b.addAllowedApplication(p)
            } catch (e: Throwable) {
                Crash.note(this, "app gone: $p", null)
            }
        }
        b.setUnderlyingNetworks(arrayOf(n))
        b.setConfigureIntent(open())
        if (Build.VERSION.SDK_INT >= 29) b.setMetered(false)
        val d = b.establish() ?: return null
        val port = Port(d)
        val r = Relay(port, Tie())
        port.relay = r
        r.start()
        return r
    }

    private fun lost(n: Network) {
        if (n != now.network) return
        Link.relay?.let {
            it.online = false                       // nothing may slip out through the phone's own link
            it.reset()
        }
        set(now.copy(phase = Phase.LOST, side = Side(), why = ""))
        if (again < 2) {
            again++
            ui.postDelayed({ if (now.phase == Phase.LOST) ask() }, 3000L * again)
        }
    }

    private fun none() {
        if (now.phase != Phase.LOST && Link.relay == null) quit(Phase.FAIL, "none")
        else {
            release()
            set(now.copy(phase = Phase.LOST, side = Side(), why = "none"))
        }
    }

    // ------------------------------------------------------------ ending

    private fun end() {
        val r = Link.relay
        Link.relay = null
        if (r != null) {
            r.online = false
            r.stop()
        }
        net = null
        cm.bindProcessToNetwork(null)
    }

    private fun quit(p: Phase, why: String = "") {
        val s = now
        release()
        end()
        if (s.mode != Link.SAME) set(Link.State(p, s.mode, why, before = s.before))
        stopForeground(STOP_FOREGROUND_REMOVE)
        stopSelf()
    }

    private fun set(s: Link.State) {
        Link.put(s)
        when (s.phase) {
            Phase.ON -> tell("متصل بعنوانه الخاص ${s.side.ip}")
            Phase.LOST -> tell("انقطع اتصاله، والإنترنت متوقف داخله حتى يعود")
            else -> Unit
        }
    }

    private fun tell(s: String) = getSystemService(NotificationManager::class.java).notify(NOTE, note(s))

    private fun open(): PendingIntent = PendingIntent.getActivity(
        this, 1, Intent(this, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK),
        PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
    )

    private fun note(s: String): Notification = Notification.Builder(this, Notes.LINK)
        .setContentTitle("الجهاز الثاني")
        .setContentText(s)
        .setSmallIcon(R.drawable.stat)
        .setColor(0xff15479e.toInt())
        .setOngoing(true)
        .setOnlyAlertOnce(true)
        .setContentIntent(open())
        .addAction(
            Notification.Action.Builder(
                Icon.createWithResource(this, R.drawable.stat), "أوقفه",
                PendingIntent.getForegroundService(
                    this, 2, Intent(this, LinkService::class.java).setAction(STOP), PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
                ),
            ).build(),
        )
        .build()

    private fun dns(p: LinkProperties): Int {
        for (a in p.dnsServers) if (a.address.size == 4) return Relay.i32(a.address, 0)
        return 0x08080808
    }

    // ------------------------------------------------------------ what the relay needs from Android

    @Volatile
    private var net: Network? = null

    private inner class Port(private val d: ParcelFileDescriptor) : Relay.Tun {
        @Volatile
        var relay: Relay? = null
        private val fd = d.fileDescriptor
        private val bell = Os.pipe()
        private val doors = arrayOf(door(fd), door(bell[0]))

        private fun door(f: FileDescriptor) = StructPollfd().apply {
            fd = f
            events = OsConstants.POLLIN.toShort()
        }

        /** Sleeps until an app sends something, or until it is called off: an idle link costs no battery. */
        override fun read(b: ByteArray): Int = try {
            Os.poll(doors, -1)
            when {
                doors[1].revents.toInt() != 0 -> -1
                doors[0].revents.toInt() and OsConstants.POLLIN != 0 -> Os.read(fd, b, 0, b.size)
                doors[0].revents.toInt() != 0 -> -1
                else -> 0
            }
        } catch (e: ErrnoException) {
            if (e.errno == OsConstants.EAGAIN || e.errno == OsConstants.EINTR) 0 else throw IOException("read ${e.errno}")
        }

        override fun wake() {
            runCatching { Os.write(bell[1], byteArrayOf(1), 0, 1) }
        }

        override fun write(b: ByteArray, n: Int) {
            try {
                Os.write(fd, b, 0, n)
            } catch (e: ErrnoException) {
                if (e.errno != OsConstants.EAGAIN && e.errno != OsConstants.ENOBUFS) throw IOException("write ${e.errno}")
            }
        }

        /** If the tunnel ended by itself, say so instead of letting apps fall back to the phone's address unnoticed. */
        override fun close() {
            ui.post {
                val r = relay
                if (r != null && r === Link.relay) {
                    Crash.note(this@LinkService, "tunnel ended: ${r.fault}", null)
                    quit(Phase.FAIL, "vpn")
                }
            }
            runCatching { d.close() }
            bell.forEach { runCatching { Os.close(it) } }
        }
    }

    private inner class Tie : Relay.Binder {
        override fun tcp(c: SocketChannel) {
            val n = net ?: throw IOException("offline")
            try {
                n.bindSocket(c.socket())
            } catch (e: Throwable) {
                check(n)
            }
        }

        override fun udp(c: DatagramChannel) {
            val n = net ?: throw IOException("offline")
            try {
                n.bindSocket(c.socket())
            } catch (e: Throwable) {
                check(n)
            }
        }

        /** Never let a socket leave through the phone's own link by mistake. */
        private fun check(n: Network) {
            if (n != cm.boundNetworkForProcess) throw IOException("not bound")
        }
    }
}

/** What the link is waiting for. */
fun waits(s: Link.State): String = if (s.mode == Link.CELL) "نفتح بيانات الشريحة…" else "ينتظر موافقتك في نافذة أندرويد…"

/** What went wrong with the link, in words a person can act on. */
fun why(c: Context, s: Link.State): String = when (s.why) {
    "none" -> if (s.mode == Link.CELL) "لم نجد بيانات الشريحة. شغّلها من إعدادات هاتفك ثم حاول مرة أخرى."
    else "لم يتصل بالشبكة. تأكد من كلمة المرور، واختر الشبكة في نافذة أندرويد حين تظهر."
    "revoked" -> "أوقف تطبيق VPN آخر هذا الاتصال. أغلقه ثم حاول مرة أخرى."
    "vpn" -> "لم يفتح أندرويد الاتصال. حاول مرة أخرى ووافق على طلب الاتصال."
    "request" -> "رفض أندرويد طلب الشبكة. تأكد من اسم الشبكة وكلمة المرور."
    "choose" -> "اختر أولًا كيف يتصل الجهاز الثاني."
    else -> ""
}
