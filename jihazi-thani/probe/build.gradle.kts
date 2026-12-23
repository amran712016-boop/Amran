// A tiny stand-in for "some app of the phone", used only by the checks in ci/. It is never part of the product.
plugins { id("com.android.application") }

android {
    namespace = "app.jihaz.probe"
    compileSdk = 35
    defaultConfig {
        applicationId = "app.jihaz.probe"
        minSdk = 28
        targetSdk = 34
        versionCode = 1
        versionName = "1"
    }
}
