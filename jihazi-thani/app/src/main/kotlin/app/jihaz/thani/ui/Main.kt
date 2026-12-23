package app.jihaz.thani.ui

import androidx.activity.compose.BackHandler
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.material.icons.Icons
import androidx.compose.material.icons.rounded.Apps
import androidx.compose.material.icons.rounded.Checklist
import androidx.compose.material.icons.rounded.Devices
import androidx.compose.material.icons.rounded.Tag
import androidx.compose.material3.Icon
import androidx.compose.material3.NavigationBar
import androidx.compose.material3.NavigationBarItem
import androidx.compose.material3.NavigationBarItemDefaults
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.unit.dp
import androidx.lifecycle.compose.collectAsStateWithLifecycle
import app.jihaz.thani.Desk
import app.jihaz.thani.Desk.Route
import app.jihaz.thani.Hands
import app.jihaz.thani.Link
import app.jihaz.thani.shell.PairService

@Composable
fun Main(desk: Desk, hands: Hands) {
    val now by desk.now.collectAsStateWithLifecycle()
    val link by Link.state.collectAsStateWithLifecycle()
    val pairing by PairService.state.collectAsStateWithLifecycle()
    BackHandler(desk.route != Route.MAIN || desk.tab != 0) {
        when (desk.route) {
            Route.MAIN -> desk.tab = 0
            Route.PAIR, Route.FOLDER -> desk.route = Route.CREATE
            else -> desk.route = Route.MAIN
        }
    }
    Box(Modifier.fillMaxSize().background(paint.wall)) {
        if (!now.loaded) return@Box
        when (desk.route) {
            Route.MAIN -> Tabs(desk, now, link, hands)
            Route.CREATE -> CreatePage(desk, now, hands)
            Route.PAIR -> PairPage(desk, now, pairing, hands)
            Route.FOLDER -> FolderPage(desk, hands)
            Route.COPY -> PickPage(
                "انسخ إلى الجهاز الثاني", "يثبّت أندرويد نسخة جديدة من كل تطبيق، بلا حساباتك ولا بياناتك.", now.apps, emptySet(), "انسخ",
                onBack = { desk.route = Route.MAIN },
            ) { chosen ->
                desk.route = Route.MAIN
                hands.copy(now.apps.filter { it.pkg in chosen })
            }
            Route.PICKS -> PickPage(
                "تطبيقات على العنوان الثاني", "تخرج هذه التطبيقات من هاتفك بعنوان الجهاز الثاني ما دام متصلًا.", now.apps, now.picks, "احفظ",
                onBack = { desk.route = Route.MAIN },
            ) { chosen ->
                desk.route = Route.MAIN
                desk.pick(chosen)
                hands.retune()
            }
        }
    }
}

@Composable
private fun Tabs(desk: Desk, now: Desk.Now, link: Link.State, hands: Hands) {
    Scaffold(
        containerColor = Color.Transparent,
        bottomBar = {
            NavigationBar(containerColor = paint.lift, tonalElevation = 0.dp) {
                @Composable
                fun one(k: Int, name: String, icon: ImageVector) = NavigationBarItem(
                    selected = desk.tab == k, onClick = { desk.tab = k }, icon = { Icon(icon, null) }, label = { Text(name, style = Type.tiny) },
                    colors = NavigationBarItemDefaults.colors(
                        selectedIconColor = Color.White, indicatorColor = paint.enamel, selectedTextColor = paint.ink,
                        unselectedIconColor = paint.soft, unselectedTextColor = paint.soft,
                    ),
                )
                if (now.inside) one(0, "تطبيقاته", Icons.Rounded.Apps) else one(0, "الأجهزة", Icons.Rounded.Devices)
                one(1, "العنوان", Icons.Rounded.Tag)
                one(2, "الفحص", Icons.Rounded.Checklist)
            }
        },
    ) { pad: PaddingValues ->
        when (desk.tab) {
            0 -> if (now.inside) InsideTab(desk, now, link, hands, pad) else HomeTab(desk, now, link, hands, pad)
            1 -> AddressTab(desk, now, link, hands, pad)
            else -> CheckTab(now, link, hands, pad)
        }
    }
}
