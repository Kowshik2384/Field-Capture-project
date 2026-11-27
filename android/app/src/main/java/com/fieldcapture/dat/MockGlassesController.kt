package com.fieldcapture.dat

import android.content.Context
import android.net.Uri
import android.util.Log
import com.meta.wearable.dat.core.types.Permission
import com.meta.wearable.dat.core.types.PermissionStatus
import com.meta.wearable.dat.mockdevice.MockDeviceKit
import com.meta.wearable.dat.mockdevice.api.GlassesModel
import com.meta.wearable.dat.mockdevice.api.MockDeviceKitConfig
import com.meta.wearable.dat.mockdevice.api.MockGlasses
import com.meta.wearable.dat.mockdevice.api.camera.CameraFacing
import com.meta.wearable.dat.mockdevice.api.speech.MockSpeechSource
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch

data class MockState(
    val enabled: Boolean = false,
    val paired: Boolean = false,
    val poweredOn: Boolean = false,
    val unfolded: Boolean = false,
    val donned: Boolean = false,
    val feed: String = "none",
    val speechSource: String = "none",
    val lastAction: String = "",
)

/**
 * Mock Device Kit stand-in for real glasses, plus the "chaos" actions used to prove recovery:
 * power off mid-walk (closest thing the mock has to a Bluetooth drop), fold (hinge closed),
 * doff, cap-touch tap (device-initiated pause) and tap-and-hold (device stops the stream).
 *
 * What the mock cannot do (see docs/MEMO.md): real Bluetooth bandwidth / packet loss, a link that
 * degrades instead of dropping, thermal throttling, battery drain, real microphone audio frames.
 */
class MockGlassesController(private val context: Context, private val scope: CoroutineScope) {
  private val kit by lazy { MockDeviceKit.getInstance(context.applicationContext) }
  private var glasses: MockGlasses? = null
  private val _state = MutableStateFlow(MockState())
  val state: StateFlow<MockState> = _state.asStateFlow()

  private fun act(name: String, f: suspend (MockGlasses) -> Unit) {
    val g = glasses ?: return note("$name: no mock glasses paired")
    scope.launch {
      try {
        f(g)
        note(name)
      } catch (e: Exception) {
        Log.e(TAG, "$name failed", e)
        note("$name failed: ${e.message}")
      }
    }
  }

  private fun note(msg: String) { _state.value = _state.value.copy(lastAction = msg) }

  /**
   * Enable the kit (auto-registers and grants DAT permissions), pair, power on, unfold, don.
   * [liveSpeech] = route the phone's recogniser through the mock's Speech capability (voice auto /
   * glasses); otherwise mock Speech only carries text typed into the chaos panel, and the app's own
   * phone recogniser owns the mic.
   */
  fun setUp(usePhoneCamera: Boolean = true, liveSpeech: Boolean = false) {
    scope.launch {
      try {
        if (!_state.value.enabled) {
          kit.enable(MockDeviceKitConfig(initiallyRegistered = true, initialPermissionsGranted = true))
          _state.value = _state.value.copy(enabled = true)
        }
        if (glasses == null) {
          kit.pairGlasses(GlassesModel.RAYBAN_META).fold(
              onSuccess = { g -> glasses = g },
              onFailure = { e, _ -> note("pair failed: $e") },
          )
        }
        val g = glasses ?: return@launch
        g.powerOn(); g.unfold(); g.don()
        _state.value = _state.value.copy(paired = true, poweredOn = true, unfolded = true, donned = true)
        if (usePhoneCamera) {
          g.services.camera.setCameraFeed(CameraFacing.BACK)
          _state.value = _state.value.copy(feed = "phone back camera")
        }
        val src = if (liveSpeech) MockSpeechSource.LIVE_DEVICE_ASR else MockSpeechSource.INJECTED
        runCatching { g.services.speech.setTranscriptionSource(src) }
            .onSuccess { _state.value = _state.value.copy(speechSource = if (liveSpeech) "phone ASR via mock speech" else "injected text only") }
            .onFailure { _state.value = _state.value.copy(speechSource = "unavailable: ${it.message}") }
        note("mock glasses ready")
      } catch (e: Exception) {
        Log.e(TAG, "mock setup failed", e)
        note("mock setup failed: ${e.message}")
      }
    }
  }

  fun disable() {
    scope.launch {
      runCatching { glasses?.let { kit.unpairDevice(it) } }
      runCatching { kit.disable() }
      glasses = null
      _state.value = MockState(lastAction = "mock disabled")
    }
  }

  fun feedPhoneCamera() = act("feed: phone camera") {
    it.services.camera.setCameraFeed(CameraFacing.BACK)
    _state.value = _state.value.copy(feed = "phone back camera")
  }

  fun feedVideo(uri: Uri) = act("feed: video") {
    it.services.camera.setCameraFeed(uri)
    _state.value = _state.value.copy(feed = "video ${uri.lastPathSegment}")
  }

  fun capturedImage(uri: Uri) = act("photo: image") { it.services.camera.setCapturedImage(uri) }

  // ---- chaos
  fun powerOff() = act("power off") { it.powerOff(); _state.value = _state.value.copy(poweredOn = false, unfolded = false, donned = false) }
  fun powerOnAndWear() = act("power on + wear") { it.powerOn(); it.unfold(); it.don(); _state.value = _state.value.copy(poweredOn = true, unfolded = true, donned = true) }
  fun fold() = act("fold") { it.fold(); _state.value = _state.value.copy(unfolded = false, donned = false) }
  fun unfold() = act("unfold") { it.unfold(); _state.value = _state.value.copy(unfolded = true) }
  fun doff() = act("doff") { it.doff(); _state.value = _state.value.copy(donned = false) }
  fun don() = act("don") { it.don(); _state.value = _state.value.copy(donned = true) }
  fun tap() = act("cap-touch tap (pause/resume)") { it.services.captouch.tap() }
  fun tapAndHold() = act("cap-touch tap-and-hold (stop stream)") { it.services.captouch.tapAndHold() }

  /** Simulate the tech refusing / granting the glasses camera in the Meta AI app. */
  fun setCameraPermission(granted: Boolean) {
    scope.launch {
      try {
        val st = if (granted) PermissionStatus.Granted else PermissionStatus.Denied
        kit.permissions.set(Permission.CAMERA, st)
        kit.permissions.setRequestResult(Permission.CAMERA, st)
        note(if (granted) "glasses camera: allowed" else "glasses camera: denied (status + next request)")
      } catch (e: Exception) {
        note("permission change failed: ${e.message}")
      }
    }
  }

  /** Type a "spoken" command - deterministic demo/test path through the glasses Speech pipeline. */
  fun inject(text: String) = act("inject \"$text\"") {
    it.services.speech.setTranscriptionSource(MockSpeechSource.INJECTED)
    it.services.speech.simulateTranscription(text, true, 1f)
    _state.value = _state.value.copy(speechSource = "injected text")
  }

  fun liveAsr() = act("speech: live phone ASR") {
    it.services.speech.setTranscriptionSource(MockSpeechSource.LIVE_DEVICE_ASR)
    _state.value = _state.value.copy(speechSource = "phone ASR via mock speech")
  }

  companion object { private const val TAG = "FcMockGlasses" }
}
