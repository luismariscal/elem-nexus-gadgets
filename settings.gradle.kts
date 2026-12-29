pluginManagement {
    repositories {
        google()
        mavenCentral()
        gradlePluginPortal()
    }
}
dependencyResolutionManagement {
    repositoriesMode.set(RepositoriesMode.FAIL_ON_PROJECT_REPOS)
    repositories {
        google()
        mavenCentral()
    }
}

rootProject.name = "elem-gadget-launcher"

// The Android application module lives in app/ but is addressed as
// :launcher so the spec's CI invocations (e.g. :launcher:lintRelease)
// hold in this single-gadget project layout.
include(":launcher")
project(":launcher").projectDir = file("app")
include(":lint-rules")
