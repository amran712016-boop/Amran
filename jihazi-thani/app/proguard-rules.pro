# started by name from the system, from Shizuku or from another process
-keep class app.jihaz.thani.shell.ShellService { *; }
-keep class app.jihaz.thani.AdminReceiver { *; }
-keep class com.wireguard.android.backend.** { *; }
-dontwarn javax.annotation.**
-dontwarn org.jetbrains.annotations.**
