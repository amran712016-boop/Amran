package app.jihaz.thani

import android.content.Context
import android.content.Intent
import android.net.Network
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow

/** The separate connection, as the whole app sees it. */
object Link {
    enum class Phase { OFF, WAIT, ON, LOST, FAIL }

    /** Ways to connect: a Wi-Fi link of its own, the SIM, or simply what the phone uses. */
    const val WIFI = "wifi"
    const val CELL = "cell"
    const val SAME = "same"

    /** [before] is how the phone looked just before, to tell whether the router will take this for the same device. */
    data class State(
        val phase: Phase = Phase.OFF,
        val mode: String = "",
        val why: String = "",
        val side: Side = Side(),
        val before: Side = Side(),
        val network: Network? = null,
    )

    private val flow = MutableStateFlow(State())
    val state: StateFlow<State> = flow

    @Volatile
    var relay: Relay? = null

    fun put(s: State) {
        flow.value = s
    }

    /** The tunnel is for other apps. Web devices follow the network by themselves. */
    fun tunnel(c: Context) = Space.inside(c) || Space.picks(c).isNotEmpty()

    fun mode(c: Context): String = Space.prefs(c).getString("mode", "") ?: ""

    fun wanted(c: Context) = Space.prefs(c).getBoolean("wanted", false)

    fun useWifi(c: Context, ssid: String, bssid: String?, pass: String, sec: String) =
        Space.prefs(c).edit().putString("mode", WIFI).putString("ssid", ssid).putString("bssid", bssid ?: "")
            .putString("pass", pass).putString("sec", if (pass.isEmpty()) "open" else sec).commit()

    fun use(c: Context, mode: String) = Space.prefs(c).edit().putString("mode", mode).commit()

    /** Opens the link the way it was last chosen. The caller has already settled Android's VPN question. */
    fun start(c: Context) {
        Space.prefs(c).edit().putBoolean("wanted", true).commit()
        if (mode(c) != SAME) {
            if (Space.owner(c) && !Space.guarded(c)) Space.guard(c, true)
            c.startForegroundService(Intent(c, LinkService::class.java).setAction(LinkService.START))
            return
        }
        if (relay != null || flow.value.network != null) c.startService(Intent(c, LinkService::class.java).setAction(LinkService.STOP))
        if (Space.owner(c)) Space.guard(c, false)
        put(State(Phase.ON, SAME, side = Net.phone(c)))
    }

    fun stop(c: Context) {
        Space.prefs(c).edit().putBoolean("wanted", false).commit()
        if (flow.value.mode == SAME) {
            if (Space.owner(c)) Space.guard(c, true)
            put(State())
            return
        }
        c.startService(Intent(c, LinkService::class.java).setAction(LinkService.STOP))
    }

    /** The list of chosen phone apps changed. */
    fun retune(c: Context) {
        val s = flow.value
        if (s.phase == Phase.ON && s.mode != SAME) c.startForegroundService(Intent(c, LinkService::class.java).setAction(LinkService.APPS))
    }

    /** After the app was closed: sharing the phone's connection needs no service, so just say it again. */
    fun restore(c: Context) {
        if (flow.value.phase == Phase.OFF && wanted(c) && mode(c) == SAME) put(State(Phase.ON, SAME, side = Net.phone(c)))
    }
}
