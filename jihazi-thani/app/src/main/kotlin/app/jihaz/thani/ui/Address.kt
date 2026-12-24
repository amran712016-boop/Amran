package app.jihaz.thani.ui

import android.content.Intent
import android.os.Build
import android.provider.Settings
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.BatteryChargingFull
import androidx.compose.material.icons.rounded.CellTower
import androidx.compose.material.icons.rounded.Lock
import androidx.compose.material.icons.rounded.PhoneAndroid
import androidx.compose.material.icons.rounded.Visibility
import androidx.compose.material.icons.rounded.VisibilityOff
import androidx.compose.material.icons.rounded.Wifi
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Switch
import androidx.compose.material3.SwitchDefaults
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.input.VisualTransformation
import androidx.compose.ui.text.style.TextDirection
import androidx.compose.ui.unit.dp
import app.jihaz.thani.Air
import app.jihaz.thani.Apps
import app.jihaz.thani.Desk
import app.jihaz.thani.Hands
import app.jihaz.thani.Link
import app.jihaz.thani.Report
import app.jihaz.thani.Side
import app.jihaz.thani.Space
import app.jihaz.thani.Spot
import app.jihaz.thani.why
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.withContext

/** What the two addresses mean for the person, and whether something should be done about them. */
class Verdict(val text: String, val mood: Int, val twin: Boolean = false)

fun verdict(now: Desk.Now, s: Link.State): Verdict = when {
    s.mode == Link.SAME -> Verdict("يستخدم الجهاز الثاني الآن عنوان هاتفك نفسه.", 0)
    s.mode == Link.CELL ->
        if (now.phone.kind == Side.Kind.CELL || s.side.looksLike(now.phone)) Verdict("هاتفك على الشريحة أيضًا، فالعنوان واحد. شغّل الواي فاي في هاتفك ليختلف العنوانان.", -1)
        else Verdict("عنوانان مختلفان: الجهاز الثاني على الشريحة، وهاتفك على شبكته.", 1)
    now.phone.kind == Side.Kind.WIFI ->
        if (s.side.looksLike(now.phone)) Verdict("الراوتر يراهما جهازًا واحدًا.", -1, true) else Verdict("الراوتر يراهما جهازين مختلفين.", 1)
    s.before.kind == Side.Kind.WIFI && s.side.looksLike(s.before) ->
        Verdict("أخذ الجهاز الثاني العنوان الذي كان لهاتفك على هذه الشبكة، فالراوتر يراه هاتفك نفسه.", -1, true)
    now.phone.kind == Side.Kind.NONE -> Verdict("الجهاز الثاني على الشبكة وحده، وهاتفك الآن بلا إنترنت. شغّل بيانات الشريحة ليبقى هاتفك متصلًا.", 0)
    else -> Verdict("الجهاز الثاني على الواي فاي بعنوان جديد، وهاتفك على بيانات الشريحة.", 1)
}

private enum class Step { NONE, NETS, PASS, TWIN }

@Composable
fun AddressTab(desk: Desk, now: Desk.Now, link: Link.State, hands: Hands, pad: PaddingValues) {
    val c = LocalContext.current
    var step by remember { mutableStateOf(Step.NONE) }
    var spot by remember { mutableStateOf<Spot?>(null) }
    val on = link.phase == Link.Phase.ON
    val busy = link.phase == Link.Phase.WAIT

    Column(Modifier.fillMaxSize().padding(pad).verticalScroll(rememberScrollState()).padding(horizontal = 20.dp).padding(top = 14.dp, bottom = 28.dp)) {
        Text("العنوان على الشبكة", color = paint.ink, style = Type.screen)
        Spacer(Modifier.height(14.dp))
        Board {
            SideRow("هاتفك", now.phone, Report.kind(now.phone.kind))
            Rule()
            val s = if (link.mode == Link.SAME && on) now.phone else link.side
            SideRow(if (now.inside) "الجهاز الثاني" else "أجهزة الويب والتطبيقات المختارة", if (on) s else Side(), if (on) Report.kind(s.kind) else if (busy) "ينتظر موافقتك" else if (link.phase == Link.Phase.LOST) "انقطع" else "بلا عنوان")
        }
        Spacer(Modifier.height(14.dp))

        when (link.phase) {
            Link.Phase.ON -> {
                val v = verdict(now, link)
                Say(v.text, v.mood)
                Spacer(Modifier.height(14.dp))
                if (v.twin) {
                    Go("اجعله جهازًا مختلفًا") { step = Step.TWIN }
                    Spacer(Modifier.height(10.dp))
                }
                if (link.mode == Link.WIFI && now.openNet) {
                    Say("إن كانت الشبكة تطلب كرتًا أو صفحة دخول، فسجّل الدخول من هنا كأنه جهاز جديد.")
                    Spacer(Modifier.height(10.dp))
                    Quiet("افتح صفحة دخول الشبكة") {
                        val at = "http://neverssl.com"
                        val first = now.web.firstOrNull()
                        if (now.inside) Apps.web(c, at)
                        else if (first != null) hands.openWeb(first, at)
                        else hands.toast("أضف جهاز ويب أولًا من «الأجهزة»، ثم افتحها منه.")
                    }
                    Spacer(Modifier.height(10.dp))
                }
                Traffic()
                Quiet("أوقف الاتصال المستقل") { hands.disconnect() }
            }
            Link.Phase.WAIT -> {
                Go("ينتظر موافقتك في نافذة أندرويد", busy = true) { }
                Spacer(Modifier.height(10.dp))
                Quiet("ألغِ") { hands.disconnect() }
            }
            Link.Phase.LOST -> {
                Say("انقطع الاتصال المستقل. الإنترنت متوقف حتى يعود، كي لا يُستخدم عنوان هاتفك.", -1)
                Spacer(Modifier.height(14.dp))
                Go("أعد الاتصال") { hands.connect() }
                Spacer(Modifier.height(10.dp))
                Quiet("أوقف الاتصال المستقل") { hands.disconnect() }
            }
            else -> {
                val bad = why(c, link)
                if (link.phase == Link.Phase.FAIL && bad.isNotEmpty()) Say(bad, -1)
                else Say(if (now.inside) "اختر كيف يتصل الجهاز الثاني." else "اختر كيف تتصل أجهزة الويب والتطبيقات التي تختارها.")
            }
        }

        Section(if (on) "غيّر طريقة الاتصال" else "طريقة الاتصال")
        Board {
            if (Build.VERSION.SDK_INT >= 29) {
                Line(
                    "واي فاي بعنوان مستقل",
                    if (now.dual) "هاتفك يفتح اتصالين معًا: يدخل الجهاز الثاني الشبكة وحده، ويبقى هاتفك عليها."
                    else "هاتفك لا يفتح اتصالي واي فاي معًا، فيأخذ الجهاز الثاني الواي فاي، وينتقل هاتفك إلى بيانات الشريحة.",
                    Icons.Rounded.Wifi, onClick = { step = Step.NETS }, end = { Now(on && link.mode == Link.WIFI) },
                )
                Rule()
            }
            Line(
                "بيانات الشريحة", "الجهاز الثاني على الشريحة، وهاتفك على الواي فاي. يختلف العنوان على الإنترنت أيضًا، ويُحسب من باقتك.",
                Icons.Rounded.CellTower, onClick = {
                    Link.use(c, Link.CELL)
                    hands.connect()
                }, end = { Now(on && link.mode == Link.CELL) },
            )
            Rule()
            Line(
                "اتصال هاتفك نفسه", "الحسابات والتطبيقات منفصلة، والعنوان واحد.", Icons.Rounded.PhoneAndroid,
                onClick = {
                    Link.use(c, Link.SAME)
                    hands.connect()
                }, end = { Now(on && link.mode == Link.SAME) },
            )
        }

        if (now.owner) {
            Section("قفل الإنترنت")
            Board {
                Line(
                    "لا إنترنت بلا عنوان مستقل", "أندرويد نفسه يمنع تطبيقات الجهاز الثاني من استخدام عنوان هاتفك.", Icons.Rounded.Lock,
                    end = {
                        Switch(
                            now.guard, {
                                if (!Space.guard(c, it)) hands.toast("لم يقبل أندرويد هذا التغيير.")
                                desk.refresh()
                            }, enabled = !(on && link.mode == Link.SAME),
                            colors = SwitchDefaults.colors(checkedTrackColor = paint.enamel, checkedThumbColor = Color.White),
                        )
                    },
                )
            }
        }

        if (!now.awake) {
            Section("استمرار الاتصال")
            Board {
                Line(
                    "أبقه متصلًا والشاشة مطفأة", "قد يوقف توفير الطاقة هذا الاتصال. اسمح له بالعمل في الخلفية.", Icons.Rounded.BatteryChargingFull,
                    onClick = {
                        if (!Apps.show(c, Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS, c.packageName)) Apps.show(c, Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS)
                    },
                )
            }
        }

        if (!now.inside) {
            Section(
                "تطبيقات من هاتفك على العنوان الثاني", if (now.picks.isEmpty()) "اختر تطبيقًا، مثل واتساب للأعمال أو متصفح ثانٍ، ليخرج بالعنوان الثاني بدل عنوان هاتفك." else "",
                "اختر",
            ) { desk.route = Desk.Route.PICKS }
            val l = now.apps.filter { it.pkg in now.picks }
            if (l.isNotEmpty()) Board {
                l.forEachIndexed { k, a ->
                    if (k > 0) Rule()
                    Line(a.label, onClick = { Apps.open(c, a.pkg) }, lead = { AppIcon(a.pkg, 40.dp) })
                }
            }
        }

        Section("على الإنترنت", "هكذا تراك المواقع والتطبيقات.")
        Board {
            val o = desk.outside
            if (o != null) {
                OutsideRow("هاتفك", o.phone)
                Rule()
                OutsideRow("الجهاز الثاني", if (on) o.second else "")
                Rule()
                if (o.phone != null && o.second != null) {
                    Note(
                        when {
                            o.phone.isEmpty() || (on && o.second.isEmpty()) -> "لم يصل رد. تأكد من الإنترنت ثم أعد الفحص."
                            !on -> "الجهاز الثاني بلا عنوان الآن."
                            o.phone != o.second -> "عنوانان مختلفان على الإنترنت."
                            link.mode == Link.WIFI -> "العنوان على الإنترنت واحد لأن الاثنين يخرجان من الراوتر نفسه، وهما مختلفان داخل الشبكة. اختر «بيانات الشريحة» ليختلف على الإنترنت أيضًا."
                            else -> "العنوان على الإنترنت واحد."
                        },
                        Modifier.padding(vertical = 12.dp),
                    )
                    Rule()
                }
            }
            Line(if (o == null) "افحص العنوانين الآن" else "أعد الفحص", if (o == null) "يسأل خدمة عامة عن العنوان الظاهر لكل جهاز." else "", onClick = { desk.lookOutside() })
        }
    }

    when (step) {
        Step.NONE -> Unit
        Step.NETS -> NetsSheet(now, hands, { step = Step.NONE }) {
            spot = it
            step = Step.PASS
        }
        Step.PASS -> PassSheet(spot, now, { step = Step.NONE }) { ssid, pass, sec ->
            step = Step.NONE
            Link.useWifi(c, ssid, if (now.dual) spot?.free else null, pass, sec)
            hands.connect()
        }
        Step.TWIN -> TwinSheet(hands) { step = Step.NONE }
    }
}

@Composable
private fun Now(on: Boolean) {
    if (on) Text("الآن", color = paint.good, style = Type.tiny)
}

@Composable
private fun SideRow(name: String, s: Side, kind: String) {
    Row(Modifier.fillMaxWidth().padding(vertical = 14.dp), verticalAlignment = Alignment.CenterVertically) {
        Column(Modifier.weight(1f)) {
            Text(name, color = paint.ink, style = Type.strong)
            Text(kind, color = paint.soft, style = Type.small)
        }
        Column(horizontalAlignment = Alignment.End) {
            Figure(s.ip.ifEmpty { "—" }, if (s.ip.isEmpty()) paint.soft else paint.ink, Type.figure)
            if (s.mac.isNotEmpty()) Figure(s.mac, paint.soft)
        }
    }
}

@Composable
private fun OutsideRow(name: String, ip: String?) = Row(Modifier.fillMaxWidth().padding(vertical = 12.dp), verticalAlignment = Alignment.CenterVertically) {
    Text(name, Modifier.weight(1f), color = paint.ink, style = Type.strong)
    if (ip == null) Text("جارٍ الفحص…", color = paint.soft, style = Type.small) else Figure(ip.ifEmpty { "—" })
}

/** How much has gone through the separate link, as a sign that it is really being used. */
@Composable
private fun Traffic() {
    val n by produceState(0L to 0L) {
        while (true) {
            val r = Link.relay
            value = if (r == null) 0L to 0L else r.down to r.up
            delay(3000)
        }
    }
    if (n.first + n.second > 0) {
        Row(Modifier.padding(bottom = 12.dp), verticalAlignment = Alignment.CenterVertically) {
            Text("مرّ منه: نزّل", color = paint.soft, style = Type.small)
            Spacer(Modifier.width(6.dp))
            Figure(size(n.first))
            Spacer(Modifier.width(12.dp))
            Text("رفع", color = paint.soft, style = Type.small)
            Spacer(Modifier.width(6.dp))
            Figure(size(n.second))
        }
    }
}

private fun size(n: Long): String = when {
    n < 1024 * 1024 -> "%.1f KB".format(java.util.Locale.ROOT, n / 1024.0)
    n < 1024L * 1024 * 1024 -> "%.1f MB".format(java.util.Locale.ROOT, n / 1048576.0)
    else -> "%.2f GB".format(java.util.Locale.ROOT, n / 1073741824.0)
}

// ---------------------------------------------------------------- choosing a Wi-Fi network

@Composable
private fun NetsSheet(now: Desk.Now, hands: Hands, onClose: () -> Unit, onPick: (Spot?) -> Unit) {
    val c = LocalContext.current
    var need by remember { mutableStateOf(Air.need(c)) }
    var round by remember { mutableIntStateOf(0) }
    var spots by remember { mutableStateOf<List<Spot>?>(null) }
    LaunchedEffect(round, need) {
        if (need == Air.Need.NONE) {
            repeat(4) {
                val l = withContext(Dispatchers.IO) { Air.scan(c) }
                if (l.isNotEmpty() || it > 0) spots = l
                delay(2500)
            }
        } else while (need != Air.Need.NONE) {            // the person may be turning it on in the settings right now
            delay(1000)
            need = Air.need(c)
        }
    }
    Sheet(onClose) {
        when (need) {
            Air.Need.PLACE -> {
                Title("اسمح بالموقع لعرض الشبكات")
                Say("لا يعرض أندرويد شبكات الواي فاي لأي تطبيق إلا بإذن الموقع. لا يحفظ التطبيق موقعك ولا يرسله.")
                Spacer(Modifier.height(16.dp))
                Go("اسمح") { hands.askPlace { need = Air.need(c) } }
            }
            Air.Need.GPS -> {
                Title("شغّل الموقع لعرض الشبكات")
                Say("خدمة الموقع مطفأة في هاتفك، وأندرويد لا يعرض الشبكات من دونها.")
                Spacer(Modifier.height(16.dp))
                Go("افتح إعدادات الموقع") { Apps.show(c, Settings.ACTION_LOCATION_SOURCE_SETTINGS) }
            }
            Air.Need.WIFI -> {
                Title("شغّل الواي فاي أولًا")
                Spacer(Modifier.height(8.dp))
                Go("افتح إعدادات الواي فاي") { Apps.show(c, Settings.ACTION_WIFI_SETTINGS) }
            }
            Air.Need.NONE -> {
                Title("اختر الشبكة")
                val l = spots
                if (l == null) Say("نبحث عن الشبكات…")
                else if (l.isEmpty()) Say("لم تظهر شبكات بعد. انتظر ثواني ثم حدّث القائمة.")
                l?.forEachIndexed { k, s ->
                    if (k > 0) Rule()
                    val stuck = now.dual && s.here && s.free == null
                    Line(
                        s.ssid, if (stuck) "هاتفك متصل بها، وراوترها يبث نقطة واحدة، فلن ينفصل العنوان." else if (s.here) "هاتفك متصل بها" else "",
                        if (s.sec == "open") Icons.Rounded.Wifi else Icons.Rounded.Lock, onClick = { onPick(s) },
                    )
                }
                Spacer(Modifier.height(12.dp))
                Quiet("حدّث القائمة") { round++ }
            }
        }
        Spacer(Modifier.height(10.dp))
        Quiet("أكتب اسم الشبكة بنفسي") { onPick(null) }
    }
}

@Composable
private fun PassSheet(spot: Spot?, now: Desk.Now, onClose: () -> Unit, onDone: (String, String, String) -> Unit) {
    var ssid by remember { mutableStateOf(spot?.ssid ?: now.ssid) }
    var pass by remember { mutableStateOf("") }
    var show by remember { mutableStateOf(false) }
    var wrong by remember { mutableStateOf("") }
    val open = spot?.sec == "open"
    Sheet(onClose) {
        Title(spot?.ssid ?: "بيانات الشبكة")
        val ltr = Type.body.copy(textDirection = TextDirection.Ltr)
        if (spot == null) {
            OutlinedTextField(ssid, { ssid = it }, Modifier.fillMaxWidth(), label = { Text("اسم الشبكة كما هو تمامًا") }, singleLine = true, textStyle = ltr)
            Spacer(Modifier.height(12.dp))
        }
        if (open) Say("هذه الشبكة بلا كلمة مرور.")
        else OutlinedTextField(
            pass, { pass = it }, Modifier.fillMaxWidth(), label = { Text(if (spot == null) "كلمة المرور، أو اتركها فارغة إن كانت مفتوحة" else "كلمة مرور الواي فاي") }, singleLine = true, textStyle = ltr,
            visualTransformation = if (show) VisualTransformation.None else PasswordVisualTransformation(),
            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password),
            trailingIcon = {
                IconButton({ show = !show }) { Icon(if (show) Icons.Rounded.VisibilityOff else Icons.Rounded.Visibility, if (show) "أخفِ كلمة المرور" else "أظهر كلمة المرور", Modifier.size(22.dp)) }
            },
        )
        if (wrong.isNotEmpty()) {
            Spacer(Modifier.height(12.dp))
            Say(wrong, -1)
        }
        Spacer(Modifier.height(16.dp))
        Go("اتصل") {
            when {
                ssid.isEmpty() -> wrong = "اكتب اسم الشبكة."
                !open && !(spot == null && pass.isEmpty()) && pass.length < 8 -> wrong = "كلمة مرور الواي فاي 8 أحرف على الأقل."
                else -> onDone(ssid, if (open) "" else pass, spot?.sec ?: if (pass.isEmpty()) "open" else "wpa2")
            }
        }
        Spacer(Modifier.height(10.dp))
        Note("ستظهر نافذة من أندرويد. اختر الشبكة فيها ثم وافق.")
    }
}

/** The router takes both for one device: how to give each a hardware address of its own. */
@Composable
private fun TwinSheet(hands: Hands, onClose: () -> Unit) {
    Sheet(onClose) {
        Title("اجعله جهازًا مختلفًا على الراوتر")
        Say("الراوتر يعرف كل جهاز بعنوان اسمه MAC، وهاتفك يعطي الاثنين العنوان نفسه لأنهما على شبكة واحدة. غيّره مرة واحدة:")
        Spacer(Modifier.height(12.dp))
        val gear = if (Space.samsung) "افتح إعدادات الواي فاي، واضغط علامة الترس بجانب الشبكة." else "افتح إعدادات الواي فاي، ثم تفاصيل الشبكة."
        val pick = if (Space.samsung) "اضغط «عرض المزيد»، ثم «نوع عنوان MAC»، واختر «MAC الهاتف»." else "افتح «الخصوصية»، واختر «استخدام عنوان MAC للجهاز»."
        listOf(gear, pick, "ارجع إلى هنا واضغط «أعد الاتصال».").forEachIndexed { k, t -> Stage(k + 1, t) }
        Spacer(Modifier.height(16.dp))
        Go("افتح إعدادات الواي فاي") { hands.go(Intent(Settings.ACTION_WIFI_SETTINGS)) }
        Spacer(Modifier.height(10.dp))
        Quiet("أعد الاتصال") {
            onClose()
            hands.reconnect()
        }
        Spacer(Modifier.height(12.dp))
        Note("بعدها يدخل هاتفك الشبكة بعنوانه الأصلي، ويدخل الجهاز الثاني بعنوان آخر. إن كانت شبكة كروت فقد تطلب من هاتفك الدخول مرة جديدة.")
    }
}
