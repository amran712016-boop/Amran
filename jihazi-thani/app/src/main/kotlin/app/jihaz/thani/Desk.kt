package app.jihaz.thani

import android.app.Application
import android.content.pm.LauncherApps
import android.net.ConnectivityManager
import android.net.LinkProperties
import android.net.Network
import android.net.NetworkCapabilities
import android.os.Handler
import android.os.Looper
import android.os.PowerManager
import android.os.UserHandle
import android.provider.Settings
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.lifecycle.AndroidViewModel
import androidx.lifecycle.viewModelScope
import app.jihaz.thani.shell.Root
import app.jihaz.thani.web.WebDevice
import app.jihaz.thani.web.WebStore
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.async
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/** What the screens show, gathered in one place and read again whenever the phone may have changed. */
class Desk(private val app: Application) : AndroidViewModel(app) {
    enum class Route { MAIN, CREATE, PAIR, FOLDER, COPY, PICKS }

    data class Now(
        val loaded: Boolean = false,
        val inside: Boolean = false,
        val owner: Boolean = false,
        val ready: Boolean = true,
        val spaces: List<Space.Seen> = emptyList(),
        val allowed: Boolean = false,
        val refusal: Space.Refusal = Space.Refusal.UNKNOWN,
        val phone: Side = Side(),
        val dual: Boolean = false,
        val guard: Boolean = false,
        val mode: String = "",
        val ssid: String = "",
        val openNet: Boolean = false,
        val web: List<WebDevice> = emptyList(),
        val picks: Set<String> = emptySet(),
        val apps: List<AppItem> = emptyList(),
        val hidden: List<AppItem> = emptyList(),
        val developer: Boolean = false,
        val wireless: Boolean? = null,
        val notes: Boolean = true,
        val folder: Boolean = false,
        val root: Boolean = false,
        val awake: Boolean = true,
    )

    /** How both sides look from the internet. Null texts mean the question is still out. */
    data class Outside(val phone: String? = null, val second: String? = null)

    private val flow = MutableStateFlow(Now())
    val now: StateFlow<Now> = flow
    var tab by mutableIntStateOf(0)
    var route by mutableStateOf(Route.MAIN)
    var outside by mutableStateOf<Outside?>(null)
        private set

    private var reading: Job? = null
    private var again = false
    private val cm = Net.cm(app)
    private val launcher = app.getSystemService(LauncherApps::class.java)

    private val nets = object : ConnectivityManager.NetworkCallback() {
        override fun onLinkPropertiesChanged(n: Network, p: LinkProperties) = refresh()
        override fun onCapabilitiesChanged(n: Network, c: NetworkCapabilities) = Unit
        override fun onLost(n: Network) = refresh()
    }
    private val packs = object : LauncherApps.Callback() {
        override fun onPackageRemoved(p: String, u: UserHandle) = refresh()
        override fun onPackageAdded(p: String, u: UserHandle) = refresh()
        override fun onPackageChanged(p: String, u: UserHandle) = refresh()
        override fun onPackagesAvailable(p: Array<out String>, u: UserHandle, r: Boolean) = refresh()
        override fun onPackagesUnavailable(p: Array<out String>, u: UserHandle, r: Boolean) = refresh()
    }

    init {
        cm.registerDefaultNetworkCallback(nets, Handler(Looper.getMainLooper()))
        launcher.registerCallback(packs, Handler(Looper.getMainLooper()))
        Link.restore(app)
        viewModelScope.launch { Link.state.collect { refresh() } }
    }

    override fun onCleared() {
        runCatching { cm.unregisterNetworkCallback(nets) }
        runCatching { launcher.unregisterCallback(packs) }
    }

    /** Reads everything again. Calls that come while one is running are folded into one more. */
    fun refresh() {
        if (reading?.isActive == true) {
            again = true
            return
        }
        reading = viewModelScope.launch {
            do {
                again = false
                val n = withContext(Dispatchers.Default) { read().also { Doors.sync(app, it) } }
                flow.value = n
                delay(120)
            } while (again)
        }
    }

    private fun read(): Now {
        val p = Space.prefs(app)
        val inside = Space.inside(app)
        val owner = Space.owner(app)
        val spaces = if (inside) emptyList() else Space.seen(app)
        val allowed = !inside && spaces.isEmpty() && Space.allowed(app)
        return Now(
            loaded = true, inside = inside, owner = owner, ready = Space.ready(app), spaces = spaces, allowed = allowed,
            refusal = if (inside || allowed) Space.Refusal.UNKNOWN else Space.refusal(app),
            phone = Net.phone(app), dual = Net.dual(app), guard = Space.guarded(app),
            mode = Link.mode(app), ssid = p.getString("ssid", "") ?: "", openNet = p.getString("sec", "") == "open",
            web = if (inside) emptyList() else WebStore.all(app), picks = Space.picks(app), apps = Apps.list(app), hidden = Apps.hidden(app),
            developer = Space.developer(app), wireless = wireless(), notes = Notes.allowed(app),
            folder = Space.hasFolder(app), root = Root.present(),
            awake = app.getSystemService(PowerManager::class.java).isIgnoringBatteryOptimizations(app.packageName),
        )
    }

    /** Whether wireless debugging is on. Null when this phone keeps that to itself. */
    private fun wireless(): Boolean? = runCatching { Settings.Global.getInt(app.contentResolver, "adb_wifi_enabled") != 0 }.getOrNull()

    fun lookOutside() {
        outside = Outside()
        viewModelScope.launch {
            val a = async(Dispatchers.IO) { Net.outside(Net.phoneNetwork(app)) }
            val s = Link.state.value
            val b = if (s.phase == Link.Phase.ON && s.network != null) async(Dispatchers.IO) { Net.outside(s.network) } else a
            outside = Outside(a.await(), b.await())
        }
    }

    fun pick(set: Set<String>) {
        Space.picks(app, set)
        refresh()
    }

    /** Waits for the new space to appear after Android said it was made. */
    fun expect() {
        viewModelScope.launch {
            repeat(40) {
                refresh()
                delay(1500)
                if (flow.value.spaces.isNotEmpty()) return@launch
            }
        }
    }
}
