# named by Android itself, by the profile owner command, or looked up by name in the libraries
-keep class app.jihaz.thani.AdminReceiver { *; }
-keep class org.conscrypt.** { *; }
-dontwarn org.conscrypt.**
-keep class io.github.muntashirakon.** { *; }
-dontwarn io.github.muntashirakon.**
-dontwarn org.bouncycastle.**
-dontwarn javax.annotation.**
-dontwarn org.jetbrains.annotations.**
