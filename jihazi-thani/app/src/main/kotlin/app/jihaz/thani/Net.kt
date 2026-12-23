package app.jihaz.thani

import android.Manifest
import android.content.Context
import android.content.pm.PackageManager
import android.location.LocationManager
import android.net.ConnectivityManager
import android.net.LinkProperties
import android.net.Network
import android.net.NetworkCapabilities
import android.net.wifi.WifiManager
import android.os.Build
import java.net.HttpURLConnection
import java.net.Inet4Address
import java.net.Inet6Address
import java.net.URL

/** How one side looks from the network it is on. */
data class Side(val kind: Kind = Kind.NONE, val ip: String = "", val mac: String = "") {
    enum class Kind { NONE, WIFI, CELL, OTHER }

    /** A router tells devices apart by the hardware address first, and by the number it gave them after that. */
    fun looksLike(o: Side): Boolean = when {
        mac.isNotEmpty() && o.mac.isNotEmpty() -> mac == o.mac
        else -> ip.isNotEmpty() && ip == o.ip
    }
}

@Suppress("DEPRECATION")
object Net {
    fun cm(c: Context): ConnectivityManager = c.getSystemService(ConnectivityManager::class.java)

    fun wifi(c: Context): WifiManager = c.applicationContext.getSystemService(WifiManager::class.java)

    /** The connection the phone itself uses now, looking past a VPN of its own. */
    fun phoneNetwork(c: Context): Network? {
        val cm = cm(c)
        val n = cm.activeNetwork ?: return null
        val cap = cm.getNetworkCapabilities(n) ?: return n
        if (!cap.hasTransport(NetworkCapabilities.TRANSPORT_VPN)) return n
        return cm.allNetworks.firstOrNull {
            val x = cm.getNetworkCapabilities(it)
            x != null && !x.hasTransport(NetworkCapabilities.TRANSPORT_VPN) && it != Link.state.value.network &&
                x.hasCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET) &&
                (x.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) || x.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR))
        } ?: n
    }

    fun phone(c: Context): Side {
        val n = phoneNetwork(c) ?: return Side()
        return side(cm(c).getNetworkCapabilities(n), cm(c).getLinkProperties(n))
    }

    fun side(cap: NetworkCapabilities?, p: LinkProperties?): Side {
        val kind = when {
            cap == null -> Side.Kind.OTHER
            cap.hasTransport(NetworkCapabilities.TRANSPORT_WIFI) -> Side.Kind.WIFI
            cap.hasTransport(NetworkCapabilities.TRANSPORT_CELLULAR) -> Side.Kind.CELL
            else -> Side.Kind.OTHER
        }
        return side(kind, p)
    }

    fun side(kind: Side.Kind, p: LinkProperties?): Side {
        val v4 = p?.linkAddresses?.map { it.address }?.firstOrNull { it is Inet4Address }?.hostAddress
        val v6 = p?.linkAddresses?.map { it.address }?.firstOrNull { it is Inet6Address && !it.isLinkLocalAddress }?.hostAddress
        return Side(kind, v4 ?: v6?.substringBefore('%') ?: "", if (kind == Side.Kind.WIFI) mac(p) else "")
    }

    /**
     * The hardware address the router sees. Android hides it from apps, but with a random address it builds the
     * local IPv6 address out of it, so it can be read back from there. Empty when it was not built that way.
     */
    fun mac(p: LinkProperties?): String {
        for (l in p?.linkAddresses.orEmpty()) {
            val a = l.address as? Inet6Address ?: continue
            if (!a.isLinkLocalAddress) continue
            val b = a.address
            if (b[11] != 0xff.toByte() || b[12] != 0xfe.toByte()) continue
            val m = intArrayOf((b[8].toInt() and 0xff) xor 2, b[9].toInt(), b[10].toInt(), b[13].toInt(), b[14].toInt(), b[15].toInt())
            return m.joinToString(":") { "%02x".format(java.util.Locale.ROOT, it and 0xff) }
        }
        return ""
    }

    /** True when the phone can hold two Wi-Fi links at once. */
    fun dual(c: Context) = Build.VERSION.SDK_INT >= 31 && runCatching { wifi(c).isStaConcurrencyForLocalOnlyConnectionsSupported }.getOrDefault(false)

    /** Asks a public service how this network looks from the internet. Empty when nothing answered. */
    fun outside(n: Network?): String {
        if (n == null) return ""
        for (at in listOf("https://api.ipify.org", "https://checkip.amazonaws.com", "https://ipv4.icanhazip.com")) {
            val s = runCatching {
                val h = n.openConnection(URL(at)) as HttpURLConnection
                h.connectTimeout = 7000
                h.readTimeout = 7000
                h.inputStream.bufferedReader().use { it.readText().trim().take(60) }
            }.getOrDefault("")
            if (s.length in 7..45) return s
        }
        return ""
    }
}

/** One Wi-Fi network by name, however many boxes send it. */
data class Spot(val ssid: String, val sec: String, val level: Int, val here: Boolean, val free: String?)

@Suppress("DEPRECATION")
object Air {
    enum class Need { NONE, PLACE, GPS, WIFI }

    fun need(c: Context): Need = when {
        c.checkSelfPermission(Manifest.permission.ACCESS_FINE_LOCATION) != PackageManager.PERMISSION_GRANTED -> Need.PLACE
        !c.getSystemService(LocationManager::class.java).isLocationEnabled -> Need.GPS
        !Net.wifi(c).isWifiEnabled -> Need.WIFI
        else -> Need.NONE
    }

    fun scan(c: Context): List<Spot> = try {
        val w = Net.wifi(c)
        w.startScan()
        val at = w.connectionInfo?.bssid ?: ""
        val all = w.scanResults.filter { !it.SSID.isNullOrEmpty() && sec(it.capabilities) != "no" }
        val mine = all.firstOrNull { it.BSSID.equals(at, true) }
        all.groupBy { it.SSID }.map { (name, l) ->
            // A second link never goes to the box the phone is already on, and works best on another band.
            val free = l.filter { it !== mine }
                .sortedWith(compareByDescending<android.net.wifi.ScanResult> { mine != null && band(it.frequency) != band(mine.frequency) }.thenByDescending { it.level })
                .firstOrNull()
            Spot(name, sec(l[0].capabilities), l.maxOf { it.level }, mine != null && mine in l, free?.BSSID)
        }.sortedWith(compareByDescending<Spot> { it.here }.thenByDescending { it.level })
    } catch (e: Throwable) {
        Crash.note(c, "scan", e)
        emptyList()
    }

    private fun band(f: Int) = if (f < 3000) 2 else if (f < 5925) 5 else 6

    private fun sec(c: String?): String = when {
        c == null -> "open"
        "EAP" in c || "WEP" in c -> "no"
        "PSK" in c -> "wpa2"
        "SAE" in c -> "wpa3"
        else -> "open"
    }
}
