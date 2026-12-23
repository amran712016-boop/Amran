plugins {
    id("com.android.application")
}

android {
    namespace = "app.jihaz.thani"
    compileSdk = 35
    defaultConfig {
        applicationId = "app.jihaz.thani"
        minSdk = 28
        targetSdk = 32
        versionCode = 2
        versionName = "1.1"
    }
    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    lint { abortOnError = false }
}
