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

jar {
    manifest {
        attributes("Lint-Registry-v2" to "com.elemnexus.gadget.launcher.lint.GadgetIssueRegistry")
    }
}
