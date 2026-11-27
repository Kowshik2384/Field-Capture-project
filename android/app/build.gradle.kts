import java.util.Properties
import org.jetbrains.kotlin.gradle.dsl.JvmTarget

plugins {
  alias(libs.plugins.android.application)
  alias(libs.plugins.jetbrains.kotlin.android)
  alias(libs.plugins.compose.compiler)
  alias(libs.plugins.kotlin.serialization)
}

// Optional per-machine settings in android/local.properties:
//   fc_backend_url=http://192.168.1.20:8000     (your laptop's LAN IP)
//   fc_api_token=...                             (only if the backend sets FC_API_TOKEN)
//   mwdat_application_id / mwdat_client_token   (only for non-Developer-Mode builds)
val localProps = Properties().apply {
  val f = rootDir.resolve("local.properties")
  if (f.exists()) f.inputStream().use { load(it) }
}

android {
  namespace = "com.fieldcapture"
  compileSdk = 36

  buildFeatures {
    buildConfig = true
    compose = true
  }

  defaultConfig {
    applicationId = "com.fieldcapture"
    minSdk = 31 // on-device SpeechRecognizer + setCommunicationDevice need API 31
    targetSdk = 36
    versionCode = 1
    versionName = "1.0.0"

    // Developer Mode: both 0. Production: credentials from Wearables Developer Center.
    manifestPlaceholders["mwdat_application_id"] = localProps.getProperty("mwdat_application_id", "0")
    manifestPlaceholders["mwdat_client_token"] = localProps.getProperty("mwdat_client_token", "0")

    buildConfigField("String", "DEFAULT_BACKEND_URL",
        "\"${localProps.getProperty("fc_backend_url", "http://10.0.2.2:8000")}\"")
    buildConfigField("String", "DEFAULT_API_TOKEN", "\"${localProps.getProperty("fc_api_token", "")}\"")
  }

  // The quality thresholds and command vocabulary are shared with the Python backend/eval,
  // so the phone and the eval always run the same numbers.
  sourceSets["main"].assets.srcDirs("src/main/assets", "../../shared/config")

  buildTypes {
    release {
      isMinifyEnabled = false
      signingConfig = signingConfigs.getByName("debug") // demo build; not for store release
    }
  }
  compileOptions {
    sourceCompatibility = JavaVersion.VERSION_17
    targetCompatibility = JavaVersion.VERSION_17
  }
  packaging { resources { excludes += "/META-INF/{AL2.0,LGPL2.1}" } }
  testOptions { unitTests.isReturnDefaultValues = true }
}

kotlin { compilerOptions { jvmTarget = JvmTarget.JVM_17 } }

// Print the full assertion message of a failing unit test, so CI logs alone are enough to fix it.
tasks.withType<Test>().configureEach {
  testLogging {
    events(org.gradle.api.tasks.testing.logging.TestLogEvent.FAILED)
    exceptionFormat = org.gradle.api.tasks.testing.logging.TestExceptionFormat.FULL
  }
}

dependencies {
  implementation(libs.mwdat.core)
  implementation(libs.mwdat.camera)
  implementation(libs.mwdat.speech)
  implementation(libs.mwdat.mockdevice)

  implementation(libs.androidx.activity.compose)
  implementation(platform(libs.androidx.compose.bom))
  implementation(libs.androidx.material3)
  implementation(libs.androidx.lifecycle.runtime.compose)
  implementation(libs.androidx.lifecycle.process)
  implementation(libs.androidx.work)
  implementation(libs.androidx.exifinterface)
  implementation(libs.kotlinx.serialization.json)
  implementation(libs.okhttp)
  implementation(libs.mlkit.text)

  testImplementation(libs.junit)
}
