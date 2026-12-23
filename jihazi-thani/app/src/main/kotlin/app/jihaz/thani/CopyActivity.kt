package app.jihaz.thani

import android.app.PendingIntent
import android.content.BroadcastReceiver
import android.content.Context
import android.content.Intent
import android.content.pm.PackageInstaller
import android.net.Uri
import android.os.Build
import android.os.Bundle
import android.provider.Settings
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import androidx.core.content.IntentCompat
import androidx.lifecycle.lifecycleScope
import app.jihaz.thani.ui.CopyScreen
import app.jihaz.thani.ui.Look
import java.io.File
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/** One app on its way from the phone into the second device. */
data class CopyJob(val pkg: String, val label: String, val system: Boolean, val parts: List<String>, val state: State = State.WAITING) {
    enum class State { WAITING, COPYING, ASKING, DONE, SKIPPED, FAILED }

    fun pack() = Bundle().apply {
        putString("pkg", pkg)
        putString("label", label)
        putBoolean("system", system)
        putStringArray("parts", parts.toTypedArray())
    }

    companion object {
        fun unpack(b: Bundle) = CopyJob(
            b.getString("pkg", ""), b.getString("label", ""), b.getBoolean("system"), b.getStringArray("parts").orEmpty().toList(),
        )
    }
}

/** Hears from Android how each installation went. */
class CopyReceiver : BroadcastReceiver() {
    override fun onReceive(c: Context, i: Intent) {
        news.tryEmit(i)
    }

    companion object {
        val news = MutableSharedFlow<Intent>(extraBufferCapacity = 16)
    }
}

/** Runs inside the second device and installs copies of apps sent from the phone, one after another. */
class CopyActivity : ComponentActivity() {
    private val jobs = mutableStateListOf<CopyJob>()
    private var needsLeave by mutableStateOf(false)
    private var busy = -1
    private val leave = registerForActivityResult(ActivityResultContracts.StartActivityForResult()) { next() }

    override fun onCreate(b: Bundle?) {
        super.onCreate(b)
        enableEdgeToEdge()
        if (!Space.owner(this)) {
            finish()
            return
        }
        setContent {
            Look {
                CopyScreen(jobs, needsLeave, onLeave = {
                    leave.launch(Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, Uri.parse("package:$packageName")))
                }, onClose = { finish() })
            }
        }
        lifecycleScope.launch { CopyReceiver.news.collect { answer(it) } }
        if (b == null) take(intent) else finish()
    }

    override fun onNewIntent(i: Intent) {
        super.onNewIntent(i)
        take(i)
    }

    private fun take(i: Intent) {
        val l = IntentCompat.getParcelableArrayListExtra(i, "jobs", Bundle::class.java).orEmpty().map { CopyJob.unpack(it) }
        if (busy < 0) jobs.removeAll { it.state != CopyJob.State.WAITING }
        jobs.addAll(l.filter { n -> n.pkg.isNotEmpty() && jobs.none { it.pkg == n.pkg && it.state == CopyJob.State.WAITING } })
        if (jobs.isEmpty()) finish() else next()
    }

    private fun mark(k: Int, s: CopyJob.State) {
        if (k in jobs.indices) jobs[k] = jobs[k].copy(state = s)
    }

    private fun next() {
        if (busy >= 0) return
        val k = jobs.indexOfFirst { it.state == CopyJob.State.WAITING }
        if (k < 0) {
            needsLeave = false
            return
        }
        val j = jobs[k]
        if (j.system && runCatching { Space.dpm(this).enableSystemApp(Space.admin(this), j.pkg) }.isSuccess) {
            Apps.hide(this, j.pkg, false)
            mark(k, CopyJob.State.DONE)
            next()
            return
        }
        if (!packageManager.canRequestPackageInstalls()) {
            needsLeave = true
            return
        }
        needsLeave = false
        busy = k
        mark(k, CopyJob.State.COPYING)
        lifecycleScope.launch {
            val ok = withContext(Dispatchers.IO) { copy(j) }
            if (!ok) over(CopyJob.State.FAILED)
        }
    }

    private fun over(s: CopyJob.State) {
        mark(busy, s)
        busy = -1
        next()
    }

    private fun copy(j: CopyJob): Boolean {
        val pi = packageManager.packageInstaller
        var id = 0
        try {
            val sp = PackageInstaller.SessionParams(PackageInstaller.SessionParams.MODE_FULL_INSTALL)
            sp.setAppPackageName(j.pkg)
            id = pi.createSession(sp)
            pi.openSession(id).use { s ->
                j.parts.forEachIndexed { n, path ->
                    val f = File(path)
                    s.openWrite("part$n.apk", 0, f.length()).use { out ->
                        f.inputStream().use { it.copyTo(out, 1 shl 16) }
                        s.fsync(out)
                    }
                }
                val back = Intent(this, CopyReceiver::class.java).putExtra("pkg", j.pkg)
                val fl = PendingIntent.FLAG_UPDATE_CURRENT or if (Build.VERSION.SDK_INT >= 31) PendingIntent.FLAG_MUTABLE else 0
                s.commit(PendingIntent.getBroadcast(this, id, back, fl).intentSender)
            }
            return true
        } catch (e: Throwable) {
            Crash.note(this, "copy ${j.pkg}", e)
            if (id != 0) runCatching { pi.abandonSession(id) }
            return false
        }
    }

    private fun answer(i: Intent) {
        val j = jobs.getOrNull(busy) ?: return
        if (i.getStringExtra("pkg") != j.pkg) return
        when (val st = i.getIntExtra(PackageInstaller.EXTRA_STATUS, PackageInstaller.STATUS_FAILURE)) {
            PackageInstaller.STATUS_PENDING_USER_ACTION -> {
                mark(busy, CopyJob.State.ASKING)
                val ask = IntentCompat.getParcelableExtra(i, Intent.EXTRA_INTENT, Intent::class.java)
                if (ask == null) over(CopyJob.State.FAILED) else startActivity(ask)
            }
            PackageInstaller.STATUS_SUCCESS -> over(CopyJob.State.DONE)
            PackageInstaller.STATUS_FAILURE_ABORTED -> over(CopyJob.State.SKIPPED)
            else -> {
                Crash.note(this, "install ${j.pkg}: $st ${i.getStringExtra(PackageInstaller.EXTRA_STATUS_MESSAGE)}", null)
                over(CopyJob.State.FAILED)
            }
        }
    }
}
