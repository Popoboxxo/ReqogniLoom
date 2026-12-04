pluginManagement {
    repositories {
        google {
            content {
                includeGroupByRegex("com\\.android.*")
                includeGroupByRegex("com\\.google.*")
                includeGroupByRegex("androidx.*")
            }
        }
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

rootProject.name = "reqogniloom-android"

include(":app")
include(":core:network")
include(":core:auth")
include(":core:queue")
include(":core:speech")
include(":feature:capture")
include(":feature:interview")
include(":feature:search")
include(":feature:car")
