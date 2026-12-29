// Root build file: plugin versions only. Module configuration lives in
// each module's build.gradle.kts.
plugins {
    id("com.android.application") version "8.9.2" apply false
    id("org.jetbrains.kotlin.android") version "2.1.20" apply false
    id("com.chaquo.python") version "17.0.0" apply false
    id("com.google.devtools.ksp") version "2.1.20-2.0.1" apply false
    id("org.jetbrains.kotlin.jvm") version "2.1.20" apply false
    id("com.android.lint") version "8.9.2" apply false
}
