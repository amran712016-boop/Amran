package app.jihaz.thani

import android.Manifest
import android.app.admin.DevicePolicyManager
import android.content.ComponentName
import android.content.Intent
import android.content.pm.CrossProfileApps
import android.net.VpnService
import android.os.Bundle
import android.os.SystemClock
import android.widget.Toast
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.activity.viewModels
import androidx.lifecycle.lifecycleScope
import app.jihaz.thani.shell.PairService
import app.jihaz.thani.shell.Pairing
import app.jihaz.thani.ui.Look
import app.jihaz.thani.ui.Main
import app.jihaz.thani.web.WebDevice
import app.jihaz.thani.web.WebStore
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull

/** What a screen may ask of Android. */
interface Hands {
    fun create()
    fun enter(s: Space.Seen)
    fun connect()
    fun disconnect()

    /** Lets the phone back onto its Wi-Fi first, so that both sides come in as they are set up now. */
    fun reconnect()
    fun retune()
    fun askPlace(then: () -> Unit)
    fun openWeb(d: WebDevice, go: String? = null)
    fun copy(items: List<AppItem>)
    fun send(text: String)
    fun go(i: Intent): Boolean
    fun wipe()
    fun toast(s: String)
}

/** The app's own screen, the same one on the phone and inside the second device; each shows what belongs to its side. */
class MainActivity : ComponentActivity(), Hands {
    private val desk: Desk by viewModels()
    private var afterVpn: (() -> Unit)? = null
    private var afterPlace: (() -> Unit)? = null
    private var waiting: Triple<WebDevice, String?, Long>? = null

    private val askSpace = registerForActivityResult(ActivityResultContracts.StartActivityForResult()) { r ->
        // Android may report a cancel although the space is there, and may need a moment when it is: look for ourselves.
        lifecycleScope.launch {
            val patience = if (r.resultCode == RESULT_OK) 60_000L else 5_000L
            val there = withTimeoutOrNull(patience) {
                while (Space.seen(this@MainActivity).isEmpty()) delay(600)
                true
            }
            desk.refresh()
            if (there == true) desk.route = Desk.Route.MAIN
            else {
                Crash.note(this@MainActivity, "usual way: result ${r.resultCode}", null)
                toast("لم يُنشئ أندرويد المساحة. جرّب طريقة أخرى من القائمة.")
            }
        }
    }
    private val askVpn = registerForActivityResult(ActivityResultContracts.StartActivityForResult()) { r ->
        val then = afterVpn
        afterVpn = null
        if (r.resultCode == RESULT_OK) then?.invoke() else toast("لم توافق على طلب الاتصال، فبقي العنوان كما هو.")
    }
    private val askPlace = registerForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) {
        afterPlace?.invoke()
        afterPlace = null
    }

    override fun onCreate(b: Bundle?) {
        super.onCreate(b)
        enableEdgeToEdge()
        if (Space.owner(this) && !Space.ready(this)) lifecycleScope.launch {
            withContext(Dispatchers.IO) { Space.finish(applicationContext) }
            desk.refresh()
        }
        if (b == null) arrive(intent)
        lifecycleScope.launch {
            Link.state.collect { s ->
                val w = waiting
                if (w != null && s.phase == Link.Phase.ON) {
                    waiting = null
                    if (SystemClock.elapsedRealtime() - w.third < 120_000) WebStore.open(this@MainActivity, w.first, w.second)
                } else if (s.phase == Link.Phase.FAIL) waiting = null
            }
        }
        lifecycleScope.launch {
            PairService.state.collect {
                if (it is Pairing.Done) desk.expect()
                if (it !is Pairing.Idle && desk.route == Desk.Route.MAIN && it !is Pairing.Done) desk.route = Desk.Route.PAIR
            }
        }
        setContent { Look { Main(desk, this) } }
    }

    override fun onNewIntent(i: Intent) {
        super.onNewIntent(i)
        arrive(i)
    }

    override fun onResume() {
        super.onResume()
        desk.refresh()
    }

    private fun arrive(i: Intent) {
        if (i.getStringExtra("tab") == "address") {
            desk.route = Desk.Route.MAIN
            desk.tab = 1
        }
        if (i.getBooleanExtra("enter", false)) Space.seen(this).firstOrNull()?.let { enter(it) }
    }

    override fun create() {
        val i = Intent(DevicePolicyManager.ACTION_PROVISION_MANAGED_PROFILE)
        i.putExtra(DevicePolicyManager.EXTRA_PROVISIONING_DEVICE_ADMIN_COMPONENT_NAME, Space.admin(this))
        i.putExtra(DevicePolicyManager.EXTRA_PROVISIONING_SKIP_ENCRYPTION, true)
        i.putExtra("android.app.extra.PROVISIONING_ALLOW_OFFLINE", true)       // newer Android: may finish without internet
        try {
            askSpace.launch(i)
        } catch (e: Throwable) {
            Crash.note(this, "usual way", e)
            toast("لا توجد هذه الميزة في نظام هاتفك.")
        }
    }

    override fun enter(s: Space.Seen) {
        try {
            getSystemService(CrossProfileApps::class.java).startMainActivity(ComponentName(this, MainActivity::class.java), s.handle)
        } catch (e: Throwable) {
            Crash.note(this, "enter ${s.id}", e)
            toast("المساحة متوقفة الآن. شغّلها من لوحة الإعدادات السريعة أو أعد تشغيل هاتفك.")
        }
    }

    private fun vpn(then: () -> Unit) {
        val needed = Link.tunnel(this) && Link.mode(this) != Link.SAME
        // The owner of a space may name its VPN itself, so Android has nothing to ask.
        if (needed && Space.owner(this) && !Space.guarded(this)) Space.guard(this, true)
        val ask = if (needed) VpnService.prepare(this) else null
        if (ask == null) then() else {
            afterVpn = then
            askVpn.launch(ask)
        }
    }

    override fun connect() = vpn { Link.start(this) }

    override fun disconnect() = Link.stop(this)

    override fun reconnect() {
        Link.stop(this)
        lifecycleScope.launch {
            withTimeoutOrNull(20000) { while (Net.phone(this@MainActivity).kind != Side.Kind.WIFI) delay(500) }
            delay(1500)
            connect()
        }
    }

    override fun retune() {
        val s = Link.state.value
        if (s.phase == Link.Phase.ON && s.mode != Link.SAME) vpn { Link.retune(this) }
    }

    override fun askPlace(then: () -> Unit) {
        afterPlace = then
        askPlace.launch(arrayOf(Manifest.permission.ACCESS_FINE_LOCATION, Manifest.permission.ACCESS_COARSE_LOCATION))
    }

    override fun openWeb(d: WebDevice, go: String?) {
        if (Link.state.value.phase == Link.Phase.ON) WebStore.open(this, d, go)
        else {
            waiting = Triple(d, go, SystemClock.elapsedRealtime())
            desk.tab = 1
            desk.route = Desk.Route.MAIN
            toast("اختر أولًا كيف يتصل، ثم نفتحه لك.")
        }
    }

    override fun copy(items: List<AppItem>) {
        if (items.isEmpty()) return
        if (!Apps.send(this, items)) toast("تعذر الوصول إلى الجهاز الثاني. ادخل إليه مرة واحدة ثم حاول.")
    }

    override fun send(text: String) = startActivity(Intent.createChooser(Intent(Intent.ACTION_SEND).setType("text/plain").putExtra(Intent.EXTRA_TEXT, text), null))

    override fun go(i: Intent): Boolean = try {
        startActivity(i)
        true
    } catch (e: Throwable) {
        Crash.note(this, "open ${i.action}", e)
        false
    }

    override fun wipe() {
        try {
            Space.wipe(this)
        } catch (e: Throwable) {
            Crash.note(this, "wipe", e)
            toast("لم يُحذف. احذف «ملف العمل» من إعدادات هاتفك، ثم الحسابات.")
        }
    }

    override fun toast(s: String) = Toast.makeText(this, s, Toast.LENGTH_LONG).show()
}
