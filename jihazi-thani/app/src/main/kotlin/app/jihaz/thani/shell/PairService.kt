package app.jihaz.thani.shell

import android.app.Notification
import android.app.NotificationManager
import android.app.PendingIntent
import android.app.RemoteInput
import android.app.Service
import android.content.Context
import android.content.Intent
import android.graphics.drawable.Icon
import android.os.Build
import android.os.IBinder
import android.provider.Settings
import app.jihaz.thani.Crash
import app.jihaz.thani.MainActivity
import app.jihaz.thani.Notes
import app.jihaz.thani.R
import app.jihaz.thani.Space
import io.github.muntashirakon.adb.android.AdbMdns
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.Job
import kotlinx.coroutines.MainScope
import kotlinx.coroutines.cancel
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.launch
import kotlinx.coroutines.runInterruptible
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull

/** Where the wireless way of creating the second device stands. */
sealed interface Pairing {
    data object Idle : Pairing

    /** Waiting for the person to open the page with the digits. */
    data object Seek : Pairing

    /** That page is open now; only the digits are missing. */
    data object Digits : Pairing

    data class Work(val stage: Stage) : Pairing
    data class Taken(val spaces: List<Pair<Int, String>>, val detail: String) : Pairing
    data class Failed(val why: Why, val detail: String = "") : Pairing
    data class Done(val id: Int, val ours: Boolean) : Pairing

    enum class Stage { PAIR, LINK, CREATE, INSTALL, OWN, START }
    enum class Why { SHORT, CODE, LINK, REFUSED }
}

/**
 * Creates the second device with this phone's own wireless debugging.
 * It works from a notification, because Android hides the digits as soon as the person leaves the settings page.
 */
class PairService : Service() {
    companion object {
        private const val START = "start"
        private const val CODE = "code"
        private const val JOIN = "join"
        private const val ROOT = "root"
        private const val STOP = "stop"
        private const val NOTE = 9
        private const val DONE = 10
        private val flow = MutableStateFlow<Pairing>(Pairing.Idle)
        val state: StateFlow<Pairing> = flow

        private fun go(c: Context, action: String, fill: Intent.() -> Unit = {}) {
            c.startForegroundService(Intent(c, PairService::class.java).setAction(action).apply(fill))
        }

        fun start(c: Context) = go(c, START)

        /** The digits typed inside the app itself, for a split screen or a second try. */
        fun code(c: Context, digits: String) = go(c, CODE) { putExtra("code", digits) }

        fun join(c: Context, id: Int) = go(c, JOIN) { putExtra("id", id) }

        fun root(c: Context) = go(c, ROOT)

        fun stop(c: Context) {
            if (flow.value !is Pairing.Idle) go(c, STOP)
        }

        /** Opens the developer page at the wireless line, as near as Android lets an app point. */
        fun page(): Intent = Intent(Settings.ACTION_APPLICATION_DEVELOPMENT_SETTINGS).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
            .putExtra(":settings:fragment_args_key", "toggle_adb_wireless")
            .putExtra(":settings:show_fragment_args", android.os.Bundle().apply { putString(":settings:fragment_args_key", "toggle_adb_wireless") })
    }

    private val scope: CoroutineScope = MainScope()
    private val pairPort = MutableStateFlow(0)
    private val linkPort = MutableStateFlow(0)
    private var pairs: Finder? = null
    private var links: Finder? = null
    private var job: Job? = null
    private var adb: Adb? = null

    override fun onBind(i: Intent?): IBinder? = null

    override fun onStartCommand(i: Intent?, flags: Int, id: Int): Int {
        startForeground(NOTE, note())
        val x = i ?: Intent(STOP)
        when (x.action) {
            START -> if (job?.isActive != true) seek()
            CODE -> digits(RemoteInput.getResultsFromIntent(x)?.getCharSequence("code") ?: x.getStringExtra("code") ?: "")
            JOIN -> {
                val to = x.getIntExtra("id", 0)
                work { it.join(to) }
            }
            ROOT -> work(Root()) { it.make() }
            else -> {
                set(Pairing.Idle)
                over()
            }
        }
        return START_NOT_STICKY
    }

    override fun onDestroy() {
        scope.cancel()
        listOf(pairs, links).forEach { it?.stop() }
        val a = adb
        if (a != null) Thread { runCatching { a.close() } }.start()
        if (flow.value !is Pairing.Failed && flow.value !is Pairing.Done && flow.value !is Pairing.Taken) flow.value = Pairing.Idle
        super.onDestroy()
    }

    private fun set(p: Pairing) {
        flow.value = p
        val m = getSystemService(NotificationManager::class.java)
        when (p) {
            is Pairing.Done, is Pairing.Failed, is Pairing.Taken -> m.notify(DONE, note())
            Pairing.Idle -> m.cancel(DONE)
            else -> {
                m.cancel(DONE)
                m.notify(NOTE, note())
            }
        }
    }

    private fun over() {
        stopForeground(STOP_FOREGROUND_REMOVE)
        stopSelf()
    }

    private fun listen() {
        if (links != null) return
        pairs = Finder(this, AdbMdns.SERVICE_TYPE_TLS_PAIRING) { p ->
            scope.launch {
                pairPort.value = p
                if (flow.value == Pairing.Seek) set(Pairing.Digits)
            }
        }.also { it.start() }
        links = Finder(this, AdbMdns.SERVICE_TYPE_TLS_CONNECT) { p -> scope.launch { linkPort.value = p } }.also { it.start() }
    }

    private fun seek() {
        set(Pairing.Seek)
        listen()
        // Allowed once, allowed again: as soon as the feature is switched on, a second try needs no new digits.
        if (Space.prefs(this).getBoolean("paired", false)) job = scope.launch {
            repeat(12) {
                val told = linkPort.value > 0 || withTimeoutOrNull(6000) { linkPort.first { it > 0 } } != null
                // Not every phone announces the port again, so when the feature is known to be on, look for it.
                val on = runCatching { Settings.Global.getInt(contentResolver, "adb_wifi_enabled") == 1 }.getOrDefault(false)
                if ((told || on) && link(quick = true)) {
                    make { it.make() }
                    return@launch
                }
                delay(3000)
            }
        }
    }

    private fun digits(typed: CharSequence) {
        val code = typed.map { Character.digit(it, 10) }.filter { it >= 0 }.joinToString("")
        listen()
        if (code.length != 6) {
            set(Pairing.Failed(Pairing.Why.SHORT))
            return
        }
        job?.cancel()
        job = scope.launch {
            set(Pairing.Work(Pairing.Stage.PAIR))
            val said = pair(code)
            if (said != null) {
                set(Pairing.Failed(Pairing.Why.CODE, said))
                return@launch
            }
            Space.prefs(this@PairService).edit().putBoolean("paired", true).apply()
            if (link(quick = false)) make { it.make() } else set(Pairing.Failed(Pairing.Why.LINK))
        }
    }

    private suspend fun client(): Adb = adb ?: withContext(Dispatchers.IO) { Adb(this@PairService) }.also { adb = it }

    /** Null when the phone accepted the digits, or what it said. */
    private suspend fun pair(code: String): String? {
        val a = client()
        val told = pairPort.value.takeIf { it > 0 } ?: withTimeoutOrNull(5000) { pairPort.first { it > 0 } }
        val ports = if (told != null) listOf(told) else Adb.ports().filter { it != linkPort.value }
        var said = if (ports.isEmpty()) "no open pairing port" else ""
        for (p in ports) {
            val ok = withTimeoutOrNull(15000) {
                runInterruptible(Dispatchers.IO) {
                    runCatching { a.pair(Adb.HOST, p, code) }.getOrElse {
                        said = "$p: $it"
                        false
                    }
                }
            }
            if (ok == true) return null
        }
        Crash.note(this, "pairing: $said", null)
        return said.ifEmpty { "the digits were not accepted" }
    }

    private suspend fun link(quick: Boolean): Boolean {
        val a = client()
        if (a.isConnected) return true
        repeat(if (quick) 1 else 4) {
            val told = linkPort.value.takeIf { it > 0 } ?: if (quick) null else withTimeoutOrNull(5000) { linkPort.first { it > 0 } }
            val ports = if (told != null) listOf(told) else Adb.ports().filter { it != pairPort.value }
            for (p in ports) {
                val ok = withTimeoutOrNull(15000) {
                    runInterruptible(Dispatchers.IO) {
                        runCatching { a.connect(Adb.HOST, p) }.getOrElse {
                            if (!quick) Crash.note(this@PairService, "debugging port $p: $it", null)
                            false
                        }
                    }
                }
                if (ok == true) return true
                if (p == linkPort.value) linkPort.value = 0        // an old announcement; the next look is a fresh one
            }
            if (!quick) delay(1500)
        }
        return false
    }

    /** Runs a job in a shell we already have, or in the wireless one if it is still open. */
    private fun work(sh: Shell? = null, what: (Maker) -> Maker.End) {
        job?.cancel()
        job = scope.launch {
            set(Pairing.Work(Pairing.Stage.LINK))
            if (sh != null) make(sh, what)
            else {
                listen()
                if (link(quick = false)) make(null, what) else set(Pairing.Failed(Pairing.Why.LINK))
            }
        }
    }

    private suspend fun make(sh: Shell? = null, what: (Maker) -> Maker.End) {
        val shell = sh ?: client()
        val end = withContext(Dispatchers.IO) {
            runCatching {
                what(Maker(this@PairService, shell) { s ->
                    val stage = when (s) {
                        Maker.Step.CREATE -> Pairing.Stage.CREATE
                        Maker.Step.INSTALL -> Pairing.Stage.INSTALL
                        Maker.Step.OWN -> Pairing.Stage.OWN
                        Maker.Step.START -> Pairing.Stage.START
                    }
                    scope.launch { set(Pairing.Work(stage)) }
                })
            }.getOrElse {
                Crash.note(this@PairService, "making the space", it)
                Maker.End.Failed(Maker.Step.CREATE, it.toString())
            }
        }
        delay(50)                                      // let the last step be shown before the result
        when (end) {
            is Maker.End.Made -> {
                // The door the person opened for this is closed again behind us.
                if (sh == null) withTimeoutOrNull(3000) {
                    runInterruptible(Dispatchers.IO) { runCatching { shell.run("settings put global adb_wifi_enabled 0") } }
                }
                set(Pairing.Done(end.id, end.ours))
                over()
            }
            is Maker.End.Taken -> {
                Crash.note(this, "no room for a space: ${end.detail} ${end.spaces}", null)
                set(Pairing.Taken(end.spaces, end.detail))
            }
            is Maker.End.Failed -> {
                Crash.note(this, "space refused at ${end.at}: ${end.detail}", null)
                set(Pairing.Failed(Pairing.Why.REFUSED, end.detail))
            }
        }
    }

    // ------------------------------------------------------------ the notification

    private fun note(): Notification {
        val p = flow.value
        val b = Notification.Builder(this, Notes.PAIR)
            .setSmallIcon(R.drawable.stat)
            .setColor(0xff15479e.toInt())
            .setContentTitle(title(p))
            .setContentText(text(p))
            .setStyle(Notification.BigTextStyle().bigText(text(p)))
            .setOnlyAlertOnce(p !is Pairing.Digits)
            .setAutoCancel(true)
            .setContentIntent(
                PendingIntent.getActivity(
                    this, 3, Intent(this, MainActivity::class.java).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK),
                    PendingIntent.FLAG_UPDATE_CURRENT or PendingIntent.FLAG_IMMUTABLE,
                ),
            )
        val asks = p == Pairing.Idle || p == Pairing.Seek || p == Pairing.Digits || p is Pairing.Failed && p.why != Pairing.Why.REFUSED
        if (asks) b.addAction(reply())
        if (p is Pairing.Work) b.setProgress(0, 0, true)
        return b.build()
    }

    private fun reply(): Notification.Action {
        val i = Intent(this, PairService::class.java).setAction(CODE)
        val fl = PendingIntent.FLAG_UPDATE_CURRENT or if (Build.VERSION.SDK_INT >= 31) PendingIntent.FLAG_MUTABLE else 0
        return Notification.Action.Builder(Icon.createWithResource(this, R.drawable.stat), "اكتب الرمز", PendingIntent.getForegroundService(this, 4, i, fl))
            .addRemoteInput(RemoteInput.Builder("code").setLabel("الأرقام الستة").build())
            .build()
    }

    private fun title(p: Pairing) = when (p) {
        Pairing.Idle, Pairing.Seek -> "بانتظار رمز الإقران"
        Pairing.Digits -> "اكتب الأرقام الستة هنا"
        is Pairing.Work -> "ننشئ جهازك الثاني"
        is Pairing.Taken -> "المكان مشغول بمساحة أخرى"
        is Pairing.Failed -> "لم يكتمل الإنشاء"
        is Pairing.Done -> "جهازك الثاني جاهز"
    }

    private fun text(p: Pairing) = say(p)
}

/** The same state in words, for the notification and for the screen. */
fun say(p: Pairing): String = when (p) {
    Pairing.Idle, Pairing.Seek -> "افتح «تصحيح الأخطاء اللاسلكي»، واضغط «إقران الجهاز باستخدام رمز الإقران»، ثم اكتب الرمز هنا."
    Pairing.Digits -> "اضغط «اكتب الرمز» وأدخل الأرقام الظاهرة في النافذة."
    is Pairing.Work -> when (p.stage) {
        Pairing.Stage.PAIR -> "نتحقق من الرمز…"
        Pairing.Stage.LINK -> "نتصل بخدمة هاتفك…"
        Pairing.Stage.CREATE -> "ننشئ المساحة المعزولة…"
        Pairing.Stage.INSTALL -> "نضع التطبيق فيها…"
        Pairing.Stage.OWN -> "نجعلها تحت إدارتك…"
        Pairing.Stage.START -> "نشغّلها…"
    }
    is Pairing.Taken -> "افتح «جهازي الثاني» لترى المساحة الموجودة وما يمكنك فعله."
    is Pairing.Failed -> when (p.why) {
        Pairing.Why.SHORT -> "الرمز ستة أرقام. أعد كتابته."
        Pairing.Why.CODE -> "لم يقبل هاتفك الرمز. أغلق نافذة الرمز، وافتحها من جديد، واكتب الرمز الجديد."
        Pairing.Why.LINK -> "قُبل الرمز، لكن الاتصال لم يُفتح. أطفئ «تصحيح الأخطاء اللاسلكي» وشغّله، ثم حاول مرة أخرى."
        Pairing.Why.REFUSED -> "رفض هاتفك إنشاء المساحة. افتح «الفحص» وأرسل التقرير لنعرف السبب."
    }
    is Pairing.Done -> "افتح «جهازي الثاني» وادخل إليه."
}
