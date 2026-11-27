package com.fieldcapture

import android.Manifest
import android.os.Bundle
import android.view.WindowManager
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.result.contract.ActivityResultContracts
import androidx.lifecycle.lifecycleScope
import com.fieldcapture.diag.Diagnostics
import com.fieldcapture.settings.AppSettings
import com.fieldcapture.ui.CrashScreen
import com.fieldcapture.ui.MainScreen
import com.fieldcapture.ui.ScreenActions
import com.meta.wearable.dat.core.Wearables
import com.meta.wearable.dat.core.types.Permission
import com.meta.wearable.dat.core.types.PermissionStatus
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.launch

class MainActivity : ComponentActivity() {
  private val graph by lazy { (application as FieldCaptureApp).graph }
  private val datPermissions = MutableStateFlow("unknown")

  private val androidPermissions = registerForActivityResult(ActivityResultContracts.RequestMultiplePermissions()) {
    graph.startOnce()          // app-scoped and idempotent: an Activity re-create doesn't start things twice
    refreshDatPermissions()
  }

  // DAT permissions go through the Meta AI app (mock: MockDeviceKit permissions)
  private val datPermissionLauncher = registerForActivityResult(Wearables.RequestPermissionContract()) { result ->
    result.onSuccess { status -> datPermissions.value = "last request: $status" }
        .onFailure { e, _ -> datPermissions.value = "request failed: ${e.description}" }
    graph.glasses.retryCapabilities()   // camera/speech that were skipped for lack of permission
    refreshDatPermissions()
  }

  override fun onCreate(savedInstanceState: Bundle?) {
    super.onCreate(savedInstanceState)
    // After a crash (or if the app could not start), show the crash and its logs first, before
    // the code that crashed runs again, so it can be sent off without a cable or a laptop.
    val app = application as FieldCaptureApp
    if (!app.isReady || Diagnostics.hasUnseenCrash(this)) {
      val settings = AppSettings(this)
      setContent {
        CrashScreen(this, settings, startupFailed = !app.isReady, onContinue = {
          Diagnostics.markCrashSeen(this)
          recreate()
        })
      }
      return
    }
    // DAT pauses the raw glasses stream when the app is hidden: keep the screen on (and over the
    // lock screen) during a walk-through.
    window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
    setShowWhenLocked(true)
    androidPermissions.launch(arrayOf(
        Manifest.permission.BLUETOOTH_CONNECT, Manifest.permission.CAMERA,
        Manifest.permission.RECORD_AUDIO, Manifest.permission.POST_NOTIFICATIONS,
    ))
    setContent {
      MainScreen(graph, datPermissions, ScreenActions(
          register = { if (graph.datReady.value) Wearables.startRegistration(this) },
          unregister = { if (graph.datReady.value) Wearables.startUnregistration(this) },
          requestCamera = { if (graph.datReady.value) datPermissionLauncher.launch(Permission.CAMERA) },
          requestMic = { if (graph.datReady.value) datPermissionLauncher.launch(Permission.MICROPHONE) },
          setUpMock = { graph.setUpMock() },
      ))
    }
  }

  private fun refreshDatPermissions() {
    if (!graph.datReady.value) return
    lifecycleScope.launch {
      val parts = mutableListOf<String>()
      for (p in listOf(Permission.CAMERA, Permission.MICROPHONE)) {
        Wearables.checkPermissionStatus(p).fold(
            onSuccess = { parts += "$p=${if (it == PermissionStatus.Granted) "granted" else it.toString()}" },
            onFailure = { e, _ -> parts += "$p=? (${e.description})" },
        )
      }
      datPermissions.value = parts.joinToString("  ")
    }
  }
}
