import java.util.Properties

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
    id("com.chaquo.python")
    id("com.google.devtools.ksp")
}

val sdkVersionProps = Properties().apply {
    val f = file("../sdk.properties")
    if (f.exists()) f.inputStream().use { load(it) }
}

android {
    namespace = "com.elemnexus.gadget.launcher"
    compileSdk = 36

    defaultConfig {
        applicationId = "com.elemnexus.gadget.launcher"
        minSdk = 26
        targetSdk = 36
        versionCode = 1
        versionName = "1.0.0"

        // G6: arbitrary activity intents are an enabled, consent-gated
        // design (Spec v1.4.1 §0 G6 / Launcher §2). Mirrors the manifest
        // meta-data ai.elemnexus.gadget.ARBITRARY_INTENTS.
        buildConfigField("boolean", "ARBITRARY_INTENTS_ENABLED", "true")
        // FIX-PASS-002 (META-BRIDGE-014 §4): BLE pairing is CUT from
        // the certifiable surface. The certified build ships it
        // DISABLED — a build-time constant, not an in-app toggle:
        // flipping it requires a rebuild and a new review. The BLE
        // code stays in tree as an explicitly experimental path and
        // is NOT part of the certified pairing claim (the certified
        // path is SDK-token paste + sign-in mint only).
        buildConfigField("boolean", "BLE_PAIRING_ENABLED", "false")
        // Pinned upstream SDK commit (G1). Full hash in ../VENDOR.md.
        buildConfigField("String", "SDK_PIN", "\"b1a3822\"")

        ndk {
            // G4: the launcher ships arm64-v8a only.
            abiFilters += "arm64-v8a"
        }
    }

    buildTypes {
        release {
            // Unsigned CI artifact only (C3): no signing config is ever
            // declared here. Luis signs install builds with gadget.p12.
            isMinifyEnabled = false
            proguardFiles(
                getDefaultProguardFile("proguard-android-optimize.txt"),
                "proguard-rules.pro"
            )
        }
        debug {
            isMinifyEnabled = false
        }
    }

    buildFeatures {
        buildConfig = true
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions {
        jvmTarget = "17"
    }

    // Chaquopy: Python 3.11 in-process. The upstream SDK is imported
    // straight from the vendored, unmodified tree at ../sdk/linux/src
    // (G2/C7); our overlay package lives in src/main/python/elemlaunch.
    chaquopy {
        defaultConfig {
            version = "3.11"
            buildPython("python3.11")
            pip {
                options("--timeout", "60")
                install("-r", "requirements-android.txt")
            }
        }
        sourceSets {
            getByName("main") {
                // Chaquopy 17 KTS DSL: srcDir directly on the Chaquopy
                // source set (the Groovy-era python.srcDirs form does
                // not exist in the Kotlin DSL — CI run 52626271938).
                srcDir("src/main/python")
                srcDir("../sdk/linux/src")
            }
        }
    }

    lint {
        abortOnError = true
        checkReleaseBuilds = true
    }
}

dependencies {
    implementation("androidx.core:core-ktx:1.15.0")
    implementation("androidx.activity:activity-ktx:1.10.1")
    implementation("org.jetbrains.kotlinx:kotlinx-coroutines-android:1.8.1")

    // PlacesStore is a Room store over app-private CE storage (Spec §1/§3).
    implementation("androidx.room:room-runtime:2.6.1")
    implementation("androidx.room:room-ktx:2.6.1")
    ksp("androidx.room:room-compiler:2.6.1")

    // Custom Android Lint/UAST rules (TokenSubmitCallers, Spec L1).
    lintChecks(project(":lint-rules"))

    testImplementation("junit:junit:4.13.2")
    // FIX-PASS-001 step 10: local JVM unit tests use the real org.json
    // implementation (the android.jar stub throws "not mocked").
    testImplementation("org.json:json:20240303")
}
