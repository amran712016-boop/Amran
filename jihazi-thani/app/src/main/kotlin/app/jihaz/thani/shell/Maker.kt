package app.jihaz.thani.shell

import android.content.Context
import app.jihaz.thani.Crash

/** Creates the second device through the phone's own command shell, for phones that refuse the usual way. */
class Maker(private val c: Context, private val sh: Shell, private val tell: (Step) -> Unit) {
    enum class Step { CREATE, INSTALL, OWN, START }

    sealed interface End {
        /** The space is there. [ours] when this app may manage it, and not only live in it. */
        data class Made(val id: Int, val ours: Boolean) : End

        /** Another space holds the only place this phone has for one. */
        data class Taken(val spaces: List<Pair<Int, String>>, val detail: String) : End

        data class Failed(val at: Step, val detail: String) : End
    }

    private companion object {
        /** What the space is called until it is set up and takes its proper name. */
        const val NAME = "Jihazi"
    }

    private val me = c.packageName

    fun make(): End {
        tell(Step.CREATE)
        // An earlier try may have been cut short right after the space was made: finish that one.
        var id = spaces().firstOrNull { it.second == NAME }?.first
        if (id == null) {
            val made = sh.run("pm create-user --profileOf 0 --managed $NAME")
            id = Regex("created user id (\\d+)").find(made)?.groupValues?.get(1)?.toIntOrNull()
            if (id == null) {
                val l = spaces()
                return if (l.isNotEmpty()) End.Taken(l, made) else End.Failed(Step.CREATE, made)
            }
        }
        val woke = wake(id)
        tell(Step.INSTALL)
        val put = sh.run("pm install-existing --user $id $me")
        if (!has(id)) {
            sh.run("pm remove-user $id")
            return End.Failed(Step.INSTALL, "$woke\n$put")
        }
        tell(Step.OWN)
        val own = sh.run("dpm set-profile-owner --user $id $me/.AdminReceiver")
        val ours = "Success" in own || "already set" in own
        if (!ours) Crash.note(c, "space $id is not ours: $own", null)      // it still works, with less to offer
        sh.run("settings put --user $id secure user_setup_complete 1")
        return start(id, ours)
    }

    /** Moves into a space that is already there, such as the one for doubled messaging apps. */
    fun join(id: Int): End {
        tell(Step.INSTALL)
        wake(id)
        val put = sh.run("pm install-existing --user $id $me")
        return if (has(id)) start(id, false) else End.Failed(Step.INSTALL, put)
    }

    private fun start(id: Int, ours: Boolean): End {
        tell(Step.START)
        val go = sh.run("am start --user $id -n $me/.MainActivity")
        return if ("Error" in go || "Exception" in go) End.Failed(Step.START, go) else End.Made(id, ours)
    }

    /** Starts the space and gives it a moment. Asking the phone itself to wait for it hangs on some versions. */
    private fun wake(id: Int): String {
        val said = sh.run("am start-user $id")
        repeat(25) {
            if ("UNLOCKED" in sh.run("am get-started-user-state $id")) return said
            Thread.sleep(600)
        }
        return "$said, still locked"
    }

    private fun has(id: Int) = "package:$me" in sh.run("pm list packages --user $id $me").lines()

    /** The other spaces on this phone, with the names Android keeps for them. */
    private fun spaces(): List<Pair<Int, String>> = Regex("UserInfo\\{(\\d+):([^:]*):").findAll(sh.run("pm list users"))
        .map { it.groupValues[1].toInt() to it.groupValues[2] }.filter { it.first != 0 }.toList()
}

/** The same shell through root, on phones whose owner has it. */
class Root : Shell {
    override fun run(line: String): String =
        ProcessBuilder("su", "-c", line).redirectErrorStream(true).start().let { p ->
            p.outputStream.close()
            p.inputStream.bufferedReader().use { it.readText() }.trim().also { p.waitFor() }
        }

    companion object {
        fun present() = listOf("/system/bin/su", "/system/xbin/su", "/sbin/su", "/debug_ramdisk/su", "/data/adb/ksu", "/su/bin/su")
            .any { runCatching { java.io.File(it).exists() }.getOrDefault(false) }
    }
}
