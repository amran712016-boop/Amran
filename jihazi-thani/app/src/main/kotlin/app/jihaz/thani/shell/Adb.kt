package app.jihaz.thani.shell

import android.content.Context
import android.os.Build
import app.jihaz.thani.Crash
import io.github.muntashirakon.adb.AbsAdbConnectionManager
import io.github.muntashirakon.adb.AdbPairingRequiredException
import io.github.muntashirakon.adb.android.AdbMdns
import java.io.ByteArrayOutputStream
import java.io.IOException
import java.net.InetSocketAddress
import java.net.Socket
import java.security.PrivateKey
import java.security.cert.Certificate
import java.util.Timer
import java.util.TimerTask
import java.util.concurrent.TimeUnit
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.withContext

/** Something that runs a line in the phone's own command shell and gives back what it printed. */
fun interface Shell {
    fun run(line: String): String
}

/**
 * Talks to this same phone's wireless debugging, over the loopback only.
 * The person allows it with the six digits Android shows; nothing leaves the phone and no computer is needed.
 */
class Adb(c: Context) : AbsAdbConnectionManager(), Shell {
    private val keys = Keys.load(c)

    init {
        api = Build.VERSION.SDK_INT
        hostAddress = HOST
        setTimeout(12, TimeUnit.SECONDS)
    }

    override fun getPrivateKey(): PrivateKey = keys.key

    override fun getCertificate(): Certificate = keys.cert

    override fun getDeviceName(): String = "Jihazi"

    override fun run(line: String): String {
        val out = ByteArrayOutputStream()
        val stream = openStream("shell:$line 2>&1; echo $END")
        // A command that never answers must not leave the person waiting forever.
        val guard = Timer(true)
        guard.schedule(object : TimerTask() {
            override fun run() {
                runCatching { stream.close() }
            }
        }, 45_000)
        try {
            val b = ByteArray(8192)
            while (true) {
                val n = stream.read(b, 0, b.size)
                if (n <= 0) break
                out.write(b, 0, n)
                if (out.toString("UTF-8").trimEnd().endsWith(END)) break
            }
        } catch (e: IOException) {
            if (out.size() == 0) throw e            // otherwise the command simply ended
        } finally {
            guard.cancel()
            runCatching { stream.close() }
        }
        return out.toString("UTF-8").replace("\r", "").substringBefore(END).trim()
    }

    companion object {
        const val HOST = "127.0.0.1"
        private const val END = "#ended#"

        /** Open ports of this phone in the range debugging picks from: only a knock on our own door. */
        suspend fun ports(): List<Int> = withContext(Dispatchers.IO) {
            coroutineScope {
                (30000..60999).chunked(1300).map { part -> async { part.filter { knock(it) } } }.awaitAll().flatten()
            }
        }

        private fun knock(port: Int): Boolean = try {
            Socket().use { it.connect(InetSocketAddress(HOST, port), 250) }
            true
        } catch (e: IOException) {
            false
        }

        fun needsPairing(e: Throwable): Boolean = generateSequence(e) { it.cause }.any { it is AdbPairingRequiredException }
    }
}

/** Listens for the port on which this phone's debugging service answers. */
class Finder(private val c: Context, private val kind: String, private val found: (Int) -> Unit) {
    private var mdns: AdbMdns? = null

    fun start() {
        try {
            mdns = AdbMdns(c, kind) { _, port -> if (port > 0) found(port) }.also { it.start() }
        } catch (e: Throwable) {
            Crash.note(c, "find $kind", e)
        }
    }

    fun stop() {
        runCatching { mdns?.stop() }
        mdns = null
    }
}
