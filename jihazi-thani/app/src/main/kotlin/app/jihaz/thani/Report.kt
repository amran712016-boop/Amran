package app.jihaz.thani

import android.content.Context
import android.os.Build
import app.jihaz.thani.shell.PairService
import app.jihaz.thani.shell.Pairing

/** One thing looked at, what was found, and whether it stands in the way. */
data class Finding(val title: String, val value: String, val mood: Int = 0)

/** Everything that decides whether the second device can work on this phone. */
object Report {
    fun findings(c: Context, n: Desk.Now, s: Link.State): List<Finding> = buildList {
        if (n.inside) {
            add(
                if (n.owner) Finding("المساحة المعزولة", "أنشأها هذا التطبيق ويديرها", 1)
                else Finding("المساحة المعزولة", "مساحة من هاتفك (${place(Space.kind(Space.user))})، والتطبيق ضيف فيها"),
            )
            if (n.owner) add(Finding("قفل الإنترنت بلا عنوان مستقل", if (n.guard) "مقفل" else "مفتوح", if (n.guard) 1 else 0))
        } else {
            add(
                when {
                    n.spaces.isNotEmpty() -> Finding("المساحة المعزولة", "موجودة وجاهزة", 1)
                    n.allowed -> Finding("إنشاء مساحة معزولة", "يسمح به هاتفك", 1)
                    else -> Finding("إنشاء مساحة معزولة", "يرفضه هاتفك بالطريقة العادية. ${reason(n.refusal)}", -1)
                },
            )
            val o = Space.others(c)
            add(Finding("مساحات أخرى على الهاتف", if (o.isEmpty()) "لا شيء ظاهر" else o.joinToString("، ") { "${place(Space.kind(it))} ($it)" }))
        }
        Space.knox()?.let { add(Finding("حماية Knox", if (it) "معطّلة بسبب تغيير النظام سابقًا" else "سليمة", if (it) -1 else 1)) }
        add(Finding("اتصالان واي فاي في وقت واحد", if (n.dual) "يدعمه هاتفك" else "لا يدعمه هاتفك", if (n.dual) 1 else 0))
        add(Finding("هاتفك على الشبكة", tell(n.phone)))
        add(Finding("الجهاز الثاني على الشبكة", if (s.phase == Link.Phase.ON) tell(if (s.mode == Link.SAME) n.phone else s.side) else state(s), if (s.phase == Link.Phase.FAIL) -1 else 0))
        if (!n.inside) add(Finding("خيارات المطوّر", if (n.developer) "مفعّلة" else "مطفأة"))
        val log = Crash.read(c)
        add(Finding("سجل الأخطاء", if (log.isEmpty()) "فارغ" else "فيه ملاحظات تُرسل مع التقرير", if (log.isEmpty()) 1 else 0))
    }

    private fun tell(s: Side): String = when (s.kind) {
        Side.Kind.NONE -> "بلا اتصال"
        else -> listOf(kind(s.kind), s.ip, s.mac).filter { it.isNotEmpty() }.joinToString("  ")
    }

    fun kind(k: Side.Kind) = when (k) {
        Side.Kind.NONE -> "بلا اتصال"
        Side.Kind.WIFI -> "واي فاي"
        Side.Kind.CELL -> "بيانات الشريحة"
        Side.Kind.OTHER -> "شبكة أخرى"
    }

    private fun state(s: Link.State) = when (s.phase) {
        Link.Phase.OFF -> "غير متصل"
        Link.Phase.WAIT -> "ينتظر الموافقة"
        Link.Phase.LOST -> "انقطع"
        Link.Phase.FAIL -> "لم ينجح الاتصال"
        Link.Phase.ON -> "متصل"
    }

    fun place(k: Space.Kind) = when (k) {
        Space.Kind.DUAL -> "نسخ التطبيقات المزدوجة"
        Space.Kind.FOLDER -> "المجلد الآمن"
        Space.Kind.OURS -> "ملف عمل"
    }

    fun reason(r: Space.Refusal) = when (r) {
        Space.Refusal.NEVER -> "نظام هذا الهاتف لا يحوي ميزة المساحات المعزولة."
        Space.Refusal.KNOX -> "سامسونج تمنعها لأن نظام الهاتف غُيّر سابقًا."
        Space.Refusal.DUAL -> "ميزة نسخ التطبيقات (Dual Messenger) تشغل المكان."
        Space.Refusal.FOLDER -> "المجلد الآمن موجود، وقد يكون هو السبب."
        Space.Refusal.WORK -> "على الهاتف ملف عمل آخر، ولا يتسع إلا لواحد."
        Space.Refusal.RULE -> "قيد من مسؤول الهاتف يمنع إضافة مساحات."
        Space.Refusal.DEVELOPER -> "قد يسمح بها بعد تفعيل خيارات المطوّر."
        Space.Refusal.UNKNOWN -> "لم يذكر أندرويد السبب."
    }

    /** The whole picture as plain text, to be sent as it is. It holds no accounts, no passwords and no app list. */
    fun text(c: Context, n: Desk.Now, s: Link.State): String = buildString {
        appendLine("تقرير «جهازي الثاني» ${BuildConfig.VERSION_NAME}")
        appendLine("${Build.MANUFACTURER} ${Build.MODEL}، أندرويد ${Build.VERSION.RELEASE} (${Build.VERSION.SDK_INT})، ${Build.DISPLAY}")
        appendLine("تصحيح أمني ${Build.VERSION.SECURITY_PATCH}، One UI ${Space.prop("ro.build.version.oneui").ifEmpty { "-" }}")
        findings(c, n, s).forEach { appendLine("- ${it.title}: ${it.value}") }
        appendLine("- user=${Space.user} spaces=${n.spaces.map { it.id }} others=${Space.others(c)} refusal=${n.refusal} knox=${Space.knox()}")
        appendLine("- wireless=${n.wireless} notes=${n.notes} folder=${n.folder} root=${n.root} link=${s.phase}/${s.mode}/${s.why} multi=${multi(c)}")
        val p = PairService.state.value
        if (p !is Pairing.Idle) appendLine("- pairing=$p")
        val log = Crash.read(c)
        if (log.isNotEmpty()) {
            appendLine("--- سجل الأخطاء")
            append(log.take(6000))
        }
    }

    /** Newer phones may hold two Wi-Fi links with internet on both; worth knowing even where the usual kind is missing. */
    private fun multi(c: Context) = Build.VERSION.SDK_INT >= 33 && runCatching { Net.wifi(c).isStaConcurrencyForMultiInternetSupported }.getOrDefault(false)
}
