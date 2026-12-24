package app.jihaz.thani.ui

import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.AddToHomeScreen
import androidx.compose.material.icons.rounded.CleaningServices
import androidx.compose.material.icons.rounded.Delete
import androidx.compose.material.icons.rounded.Edit
import androidx.compose.material.icons.rounded.MoreVert
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.unit.dp
import app.jihaz.thani.Desk
import app.jihaz.thani.Desk.Route
import app.jihaz.thani.Doors
import app.jihaz.thani.Hands
import app.jihaz.thani.Link
import app.jihaz.thani.Report
import app.jihaz.thani.Space
import app.jihaz.thani.web.WebDevice
import app.jihaz.thani.web.WebStore

/** The phone's side: every second device it holds, each behind its own plate. */
@Composable
fun HomeTab(desk: Desk, now: Desk.Now, link: Link.State, hands: Hands, pad: PaddingValues) {
    val c = LocalContext.current
    var naming by remember { mutableStateOf<WebDevice?>(null) }
    var fresh by remember { mutableStateOf(false) }
    var menu by remember { mutableStateOf<WebDevice?>(null) }
    var gone by remember { mutableStateOf<Pair<WebDevice, Boolean>?>(null) }

    Column(Modifier.fillMaxSize().padding(pad).verticalScroll(rememberScrollState()).padding(horizontal = 20.dp).padding(top = 14.dp, bottom = 28.dp)) {
        Text("جهازي الثاني", color = paint.ink, style = Type.screen)
        PhoneLine(now)
        Spacer(Modifier.height(18.dp))

        if (now.spaces.isEmpty()) {
            Plate(2, "الجهاز الثاني", "لم يُنشأ بعد", Tone.OUTLINE)
            Spacer(Modifier.height(14.dp))
            Say("مساحة معزولة داخل هاتفك: تطبيقاتها وحساباتها وملفاتها منفصلة، ولها عنوان على الشبكة غير عنوان هاتفك.")
            Spacer(Modifier.height(14.dp))
            Go("أنشئ الجهاز الثاني") { desk.route = Route.CREATE }
        } else {
            now.spaces.forEachIndexed { k, s ->
                if (k > 0) Spacer(Modifier.height(18.dp))
                Plate(2, if (s.kind == Space.Kind.OURS) "الجهاز الثاني" else Report.place(s.kind), "اضغط للدخول إليه", Tone.LIT) { hands.enter(s) }
            }
            Spacer(Modifier.height(14.dp))
            Go("ادخل إليه") { hands.enter(now.spaces[0]) }
            if (now.spaces.any { it.kind == Space.Kind.OURS }) {
                Spacer(Modifier.height(10.dp))
                Quiet("انسخ إليه تطبيقات من هاتفك") { desk.route = Route.COPY }
            }
            Tap("ضع أيقونته على شاشة هاتفك") { if (!Doors.pin(c, null)) hands.toast("شاشة هاتفك الرئيسية لا تقبل إضافة أيقونات.") }
        }

        val full = now.web.size >= WebStore.MAX
        Section(
            "أجهزة ويب", if (now.web.isEmpty()) "" else "لكل جهاز حسابات مستقلة، ولا يرى بعضها بعضًا.",
            if (full || now.web.isEmpty()) "" else "أضف جهازًا",
        ) { fresh = true }
        if (now.web.isEmpty()) {
            Say("جهاز من مواقع الويب بحسابات منفصلة، مثل واتساب وفيسبوك وX. يعمل فورًا على العنوان الثاني، ولا يحتاج إنشاء مساحة.")
            Spacer(Modifier.height(14.dp))
            Quiet("أضف جهاز ويب") { fresh = true }
        }
        Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
            for (d in now.web) {
                val on = link.phase == Link.Phase.ON
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Plate(
                        d.number, d.name, if (on) "" else "بلا عنوان الآن", if (on) Tone.LIT else Tone.BARE, Modifier.weight(1f),
                        address = if (on) (if (link.mode == Link.SAME) now.phone.ip else link.side.ip) else "", small = true,
                    ) { hands.openWeb(d) }
                    IconButton({ menu = d }) { Icon(Icons.Rounded.MoreVert, "خيارات ${d.name}", tint = paint.soft) }
                }
            }
        }
    }

    if (fresh) NameSheet("جهاز ويب جديد", "", "أنشئه", { fresh = false }) { name ->
        fresh = false
        val d = WebStore.create(c, name.ifBlank { "جهاز ويب" })
        desk.refresh()
        if (d != null && link.phase == Link.Phase.ON) hands.openWeb(d)
    }
    naming?.let { d ->
        NameSheet("اسم الجهاز", d.name, "احفظ", { naming = null }) { name ->
            naming = null
            if (name.isNotBlank()) WebStore.rename(c, d.slot, name)
            desk.refresh()
        }
    }
    menu?.let { d ->
        Sheet({ menu = null }) {
            Title(d.name)
            Line("ضع أيقونته على شاشة هاتفك", "تفتحه مباشرة، ورقمه عليها.", Icons.Rounded.AddToHomeScreen, onClick = {
                menu = null
                if (!Doors.pin(c, d)) hands.toast("شاشة هاتفك الرئيسية لا تقبل إضافة أيقونات.")
            })
            Line("غيّر اسمه", icon = Icons.Rounded.Edit, onClick = {
                menu = null
                naming = d
            })
            Line("امسح حساباته", "يخرج من كل المواقع ويبدأ كأنه جديد.", Icons.Rounded.CleaningServices, onClick = {
                menu = null
                gone = d to false
            })
            Line("احذف الجهاز", "بحساباته ومواقعه.", Icons.Rounded.Delete, danger = true, onClick = {
                menu = null
                gone = d to true
            })
        }
    }
    gone?.let { (d, all) ->
        Sheet({ gone = null }) {
            Title(if (all) "تحذف «${d.name}»؟" else "تمسح حسابات «${d.name}»؟")
            Say(if (all) "تُحذف حساباته ومواقعه من هاتفك. لا يمكن التراجع." else "يخرج من كل المواقع وتُمسح بياناتها من هاتفك. لا يمكن التراجع.")
            Spacer(Modifier.height(16.dp))
            Go(if (all) "احذفه" else "امسحها", danger = true) {
                gone = null
                if (all) WebStore.remove(c, d.slot) else WebStore.scrub(c, d.slot)
                desk.refresh()
            }
            Spacer(Modifier.height(10.dp))
            Quiet("تراجع") { gone = null }
        }
    }
}

/** Where the phone itself is on the network, in one line. */
@Composable
private fun PhoneLine(now: Desk.Now) {
    Row(Modifier.padding(top = 2.dp), verticalAlignment = Alignment.CenterVertically) {
        Text(if (now.phone.ip.isEmpty()) "هاتفك بلا اتصال" else "هاتفك على ${Report.kind(now.phone.kind)}", color = paint.soft, style = Type.small)
        if (now.phone.ip.isNotEmpty()) {
            Spacer(Modifier.width(10.dp))
            Figure(now.phone.ip, paint.ink)
        }
    }
}

@Composable
fun NameSheet(title: String, start: String, action: String, onClose: () -> Unit, onDone: (String) -> Unit) {
    var name by remember { mutableStateOf(start) }
    Sheet(onClose) {
        Title(title)
        OutlinedTextField(name, { name = it.take(24) }, Modifier.fillMaxWidth(), label = { Text("اسمه، مثل: العمل") }, singleLine = true)
        Spacer(Modifier.height(18.dp))
        Go(action) { onDone(name.trim()) }
    }
}
