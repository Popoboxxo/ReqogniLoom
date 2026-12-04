# Release shrinking is off for the thin client (see app/build.gradle.kts).
# When it is enabled, keep kotlinx.serialization's generated serializers and the
# Room/SQLCipher JNI surface:
# -keep class kotlinx.serialization.** { *; }
# -keep class net.sqlcipher.** { *; }
# -keep class * extends androidx.room.RoomDatabase
