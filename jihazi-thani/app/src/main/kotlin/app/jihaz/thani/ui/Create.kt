package app.jihaz.thani.ui

import android.content.Intent
import android.os.Build
import android.provider.Settings
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.systemBarsPadding
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.Bolt
import androidx.compose.material.icons.rounded.Check
import androidx.compose.material.icons.rounded.Folder
import androidx.compose.material.icons.rounded.TouchApp
import androidx.compose.material.icons.rounded.Wifi
import androidx.compose.material3.Icon
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.style.TextDirection
import androidx.compose.ui.unit.dp
import app.jihaz.thani.Desk
import app.jihaz.thani.Desk.Route
import app.jihaz.thani.Hands
import app.jihaz.thani.Report
import app.jihaz.thani.Space
import app.jihaz.thani.shell.PairService
import app.jihaz.thani.shell.Pairing
import app.jihaz.thani.shell.say
import kotlinx.coroutines.delay

@Composable
fun Paper(title: String, onBack: () -> Unit, content: @Composable ColumnScope.() -> Unit) {
    Column(Modifier.fillMaxSize().systemBarsPadding().imePadding().padding(horizontal = 20.dp)) {
        Bar(title, onBack)
        Column(Modifier.fillMaxWidth().weight(1f).verticalScroll(rememberScrollState()).padding(bottom = 28.dp), content = content)
    }
}

/** One step of a list that really is done in order. */
@Composable
fun Stage(number: Int, text: String, note: String = "", done: Boolean = false, active: Boolean = true) {
    val p = paint
    Row(Modifier.fillMaxWidth().padding(vertical = 9.dp)) {
        Box(
            Modifier.size(30.dp).clip(CircleShape).background(if (done) p.good else if (active) p.enamel else p.zinc), contentAlignment = Alignment.Center,
        ) {
            if (done) Icon(Icons.Rounded.Check, "تم", Modifier.size(18.dp), tint = if (p.dark) p.wall else Color.White)
            else Text(number.plate(), color = if (active) Color.White else p.zincInk, style = Type.strong)
        }
        Spacer(Modifier.width(14.dp))
        Column(Modifier.weight(1f)) {
            Text(text, color = if (active || done) p.ink else p.soft, style = Type.body)
            if (note.isNotEmpty()) Text(note, color = p.soft, style = Type.small)
        }
    }
}

/** Every way of making the second device that this phone may accept, the likeliest first. */
@Composable
fun CreatePage(desk: Desk, now: Desk.Now, hands: Hands) {
    val c = LocalContext.current
    LaunchedEffect(now.spaces) { if (now.spaces.isNotEmpty()) desk.route = Route.MAIN }
    Paper("إنشاء الجهاز الثاني", { desk.route = Route.MAIN }) {
        Plate(2, "الجهاز الثاني", if (now.allowed) "جاهز ليُنشأ" else "يحتاج طريقة أخرى", Tone.OUTLINE)
        Spacer(Modifier.height(16.dp))
        if (now.allowed) {
            Say("سيعرض أندرويد نافذة عن «ملف العمل». هذا اسم المساحة المعزولة في النظام، فاقبلها وأكمل.")
            Spacer(Modifier.height(16.dp))
            Go("أنشئه الآن") { hands.create() }
            Section("طرق أخرى", "إن لم تنجح الطريقة العادية.")
        } else {
            Say("هاتفك لا يقبل الطريقة العادية. ${Report.reason(now.refusal)}", -1)
            Section("طرق تعمل على هاتفك", "ابدأ بالأولى.")
        }
        val wireless = Build.VERSION.SDK_INT >= 30
        Board {
            // A phone whose Knox is broken cannot open its secure folder either, so do not send anyone there.
            val folder = now.folder && Space.knox() != true
            if (wireless) {
                Line("برمز الإقران", "من هاتفك نفسه وبلا كمبيوتر: تشغّل ميزة في الإعدادات، وتكتب رمزًا من 6 أرقام، وننشئ المساحة.", Icons.Rounded.Wifi, onClick = { desk.route = Route.PAIR })
                if (folder || now.root || !now.allowed) Rule()
            }
            if (folder) {
                Line("داخل المجلد الآمن من سامسونج", "تضيف «جهازي الثاني» إلى المجلد، فيعطي كل تطبيقاته عنوانًا مستقلًا.", Icons.Rounded.Folder, onClick = { desk.route = Route.FOLDER })
                if (now.root || !now.allowed) Rule()
            }
            if (now.root) {
                Line("بصلاحية الروت", "على هاتفك روت، فننشئها مباشرة بعد موافقتك.", Icons.Rounded.Bolt, onClick = {
                    PairService.root(c)
                    desk.route = Route.PAIR
                })
                if (!now.allowed) Rule()
            }
            if (!now.allowed) Line("جرّب الطريقة العادية على أي حال", "قد يعرض أندرويد سبب الرفض.", Icons.Rounded.TouchApp, onClick = { hands.create() })
        }
        Section("لا تريد إنشاء مساحة؟")
        Say("أضف «جهاز ويب» من صفحة الأجهزة. يعطيك حسابات منفصلة وعنوانًا مستقلًا فورًا، على أي هاتف.")
    }
}

/** The wireless way, step by step. The digits are typed into the notification, because Android hides them when its page is left. */
@Composable
fun PairPage(desk: Desk, now: Desk.Now, p: Pairing, hands: Hands) {
    val c = LocalContext.current
    var digits by remember { mutableStateOf("") }
    LaunchedEffect(Unit) {
        while (true) {                       // the person is moving between here and the settings
            desk.refresh()
            delay(1500)
        }
    }
    fun leave() {
        PairService.stop(c)
        desk.route = Route.CREATE
    }
    Paper("برمز الإقران", { leave() }) {
        when (p) {
            is Pairing.Done -> {
                Plate(2, "الجهاز الثاني", "جاهز", Tone.LIT)
                Spacer(Modifier.height(16.dp))
                Say("أُنشئ جهازك الثاني، وأطفأنا «تصحيح الأخطاء اللاسلكي» بعد الانتهاء.", 1)
                if (!p.ours) {
                    Spacer(Modifier.height(8.dp))
                    Note("أندرويد يعامل «جهازي الثاني» ضيفًا في هذه المساحة، فأضف إليها التطبيقات من المتجر.")
                }
                Spacer(Modifier.height(8.dp))
                Note("لتظهر تطبيقاته في قائمة تطبيقات هاتفك أيضًا، أعد تشغيل الهاتف مرة واحدة.")
                Spacer(Modifier.height(16.dp))
                Go("ادخل إليه") {
                    PairService.stop(c)
                    desk.route = Route.MAIN
                    now.spaces.firstOrNull()?.let { hands.enter(it) } ?: desk.expect()
                }
                return@Paper
            }
            is Pairing.Work -> {
                Plate(2, "الجهاز الثاني", "نعمل عليه الآن", Tone.OUTLINE)
                Spacer(Modifier.height(12.dp))
                val k = p.stage.ordinal
                listOf("التحقق من الرمز", "الاتصال بخدمة هاتفك", "إنشاء المساحة المعزولة", "وضع التطبيق فيها", "جعلها تحت إدارتك", "تشغيلها")
                    .forEachIndexed { n, t -> Stage(n + 1, t, done = n < k, active = n == k) }
                Spacer(Modifier.height(12.dp))
                Go("لحظات…", busy = true) { }
                return@Paper
            }
            is Pairing.Taken -> {
                Say("على هاتفك مساحة أخرى تشغل المكان الوحيد المتاح، فلم تُنشأ مساحة جديدة.", -1)
                Section("استخدم المساحة الموجودة", "نضع «جهازي الثاني» داخلها، فتأخذ كل تطبيقاتها العنوان المستقل. لا يُحذف منها شيء.")
                Board {
                    p.spaces.forEachIndexed { n, (id, name) ->
                        if (n > 0) Rule()
                        Line(Report.place(Space.kind(id)), "اسمها في النظام: $name ($id)", Icons.Rounded.Folder, onClick = { PairService.join(c, id) })
                    }
                }
                Spacer(Modifier.height(16.dp))
                Quiet("رجوع") { leave() }
                return@Paper
            }
            else -> Unit
        }

        if (p is Pairing.Failed) {
            Say(say(p), -1)
            if (p.why == Pairing.Why.REFUSED && p.detail.isNotEmpty()) {
                Spacer(Modifier.height(8.dp))
                Text(p.detail.take(400), color = paint.soft, style = Type.small.copy(textDirection = TextDirection.Ltr))
            }
            Spacer(Modifier.height(8.dp))
        } else Say("ميزة في أندرويد تسمح للتطبيق بتنفيذ أمر الإنشاء من هاتفك نفسه. تفعلها مرة واحدة فقط.")
        Spacer(Modifier.height(8.dp))

        val on = p != Pairing.Idle
        val developer = now.developer
        val wireless = now.wireless == true
        Stage(1, "فعّل خيارات المطوّر", if (developer) "" else if (Space.samsung) "حول الهاتف ← معلومات البرنامج ← اضغط «رقم الإصدار» 7 مرات." else "حول الهاتف ← اضغط «رقم الإصدار» 7 مرات.", developer)
        if (!developer) Quiet("افتح معلومات الهاتف") { hands.go(Intent(Settings.ACTION_DEVICE_INFO_SETTINGS)) }
        Stage(2, "ابدأ الانتظار هنا", "يظهر إشعار ستكتب فيه الرمز.", on, developer)
        if (developer && !on) {
            if (!now.notes) {
                Say("إشعارات التطبيق مغلقة، ولن يظهر مكان كتابة الرمز. اسمح بها أولًا.", -1)
                Spacer(Modifier.height(8.dp))
                Go("اسمح بالإشعارات") { hands.go(Intent(Settings.ACTION_APP_NOTIFICATION_SETTINGS).putExtra(Settings.EXTRA_APP_PACKAGE, c.packageName)) }
            } else Go("ابدأ وافتح الإعدادات") {
                PairService.start(c)
                hands.go(PairService.page())
            }
        }
        Stage(3, "شغّل «تصحيح الأخطاء اللاسلكي»", "في خيارات المطوّر، واسمه بالإنجليزية Wireless debugging. يحتاج أن يكون هاتفك على واي فاي.", wireless, on)
        Stage(4, "افتحه واضغط «إقران الجهاز باستخدام رمز الإقران»", "Pair device with pairing code. تظهر نافذة فيها 6 أرقام، فاتركها مفتوحة.", p == Pairing.Digits, on)
        Stage(5, "انزل شريط الإشعارات واكتب الأرقام", "ثم نكمل وحدنا وترى «جهازك الثاني جاهز».", false, on)
        if (on) {
            Spacer(Modifier.height(12.dp))
            Go("افتح خيارات المطوّر") { hands.go(PairService.page()) }
            Section("أو اكتب الرمز هنا", "إن كنت تستخدم الشاشة المقسومة.")
            OutlinedTextField(
                digits, { digits = it.take(6) }, Modifier.fillMaxWidth(), label = { Text("الأرقام الستة") }, singleLine = true,
                textStyle = Type.figure.copy(textDirection = TextDirection.Ltr), keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
            )
            Spacer(Modifier.height(12.dp))
            Quiet("تحقق من الرمز") {
                PairService.code(c, digits)
                digits = ""
            }
        }
    }
}

/** Samsung's own locked folder as the second device: this app goes in, and carries the rest from there. */
@Composable
fun FolderPage(desk: Desk, hands: Hands) {
    val c = LocalContext.current
    Paper("داخل المجلد الآمن", { desk.route = Route.CREATE }) {
        Say("المجلد الآمن مساحة معزولة من سامسونج. حين تضع «جهازي الثاني» فيه، يعطي كل ما داخله عنوانًا مستقلًا.")
        Spacer(Modifier.height(10.dp))
        Stage(1, "افتح المجلد الآمن", "وسجّل الدخول إليه إن طلب ذلك.")
        Stage(2, "اضغط علامة + ثم «إضافة تطبيقات»", "اختر «جهازي الثاني» والتطبيقات التي تريدها فيه.")
        Stage(3, "افتح «جهازي الثاني» من داخل المجلد", "ومن «العنوان» اختر كيف يتصل.")
        Spacer(Modifier.height(16.dp))
        Go("افتح المجلد الآمن") {
            val i = Space.folder(c)
            if (i == null || !hands.go(i)) {
                hands.toast("فعّل المجلد الآمن أولًا من «الأمان والخصوصية» في الإعدادات.")
                hands.go(Intent(Settings.ACTION_SECURITY_SETTINGS))
            }
        }
    }
}
