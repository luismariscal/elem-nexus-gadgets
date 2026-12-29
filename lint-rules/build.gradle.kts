plugins {
    id("java-library")
    id("org.jetbrains.kotlin.jvm") version "2.1.20"
}

java {
    sourceCompatibility = JavaVersion.VERSION_17
    targetCompatibility = JavaVersion.VERSION_17
}

dependencies {
    compileOnly("com.android.tools.lint:lint-api:31.9.2")
    compileOnly("com.android.tools.lint:lint-checks:31.9.2")
    compileOnly("com.google.code.gson:gson:2.11.0")
}

// KTS: the bare `jar { }` accessor does not exist for a java-library
// project (CI run 52631975404) — configure the Jar task by name.
tasks.named<Jar>("jar") {
    manifest {
        attributes("Lint-Registry-v2" to "com.elemnexus.gadget.launcher.lint.GadgetIssueRegistry")
    }
}
