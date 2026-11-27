package com.fieldcapture

import android.app.Application
import android.util.Log
import androidx.lifecycle.DefaultLifecycleObserver
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleOwner
import androidx.lifecycle.ProcessLifecycleOwner
import com.fieldcapture.capture.CaptureCoordinator
import com.fieldcapture.capture.Ocr
import com.fieldcapture.capture.QualityGate
import com.fieldcapture.capture.QualityThresholds
import com.fieldcapture.dat.GlassesLink
import com.fieldcapture.dat.MockGlassesController
import com.fieldcapture.diag.Diagnostics
import com.fieldcapture.data.JobStore
import com.fieldcapture.feedback.Speaker
import com.fieldcapture.job.JobController
import com.fieldcapture.service.FieldSessionService
import com.fieldcapture.settings.AppSettings
import com.fieldcapture.sync.SyncScheduler
import com.fieldcapture.sync.Uploader
import com.fieldcapture.voice.CommandParser
import com.fieldcapture.voice.PhoneSpeechInput
import com.fieldcapture.voice.Vocabulary
import com.fieldcapture.voice.VoiceRouter
import com.meta.wearable.dat.core.Wearables
import java.util.concurrent.atomic.AtomicBoolean
import kotlinx.coroutines.CoroutineExceptionHandler
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.distinctUntilChanged
import kotlinx.coroutines.flow.drop
import kotlinx.coroutines.flow.map
import kotlinx.coroutines.launch

class FieldCaptureApp : Application() {
  lateinit var graph: AppGraph
    private set

  /** Set when building the app graph failed; MainActivity then shows the crash screen instead. */
  var startupError: Throwable? = null
    private set

  val isReady: Boolean get() = startupError == null && this::graph.isInitialized

  override fun onCreate() {
    super.onCreate()
    Diagnostics.install(this)   // first: a crash anywhere after this is saved and shown next launch
    // Wearables.initialize is NOT called here: DAT needs BLUETOOTH_CONNECT granted first
    // (Meta's samples initialise from the permission callback). See AppGraph.startOnce().
    try {
      graph = AppGraph(this)
    } catch (e: Throwable) {
      startupError = e
      Diagnostics.saveCrash(this, "app start", e)
      Log.e("FieldCapture", "app graph failed to build", e)
    }
  }
}

/** Manual dependency graph: one instance of everything, app-scoped (survives activity restarts). */
class AppGraph(private val app: Application) {
  /** A crash in one collector must not take the walk-through down with it. */
  private val crashGuard = CoroutineExceptionHandler { _, e -> Log.e("FieldCapture", "uncaught in app scope", e) }
  val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate + crashGuard)
  val settings = AppSettings(app)
  val store = JobStore(app)
  val speaker = Speaker(app)
  val thresholds = QualityThresholds.parse(app.assets.open("quality_thresholds.json").bufferedReader().readText())
  val vocabulary = Vocabulary.parse(app.assets.open("vocabulary.json").bufferedReader().readText())
  val parser = CommandParser(vocabulary)
  val glasses = GlassesLink(scope)
  val mock = MockGlassesController(app, scope)
  val phoneSpeech = PhoneSpeechInput(app)
  /** Voice mode is fixed for the app's lifetime: speech wiring (mock source, glasses Speech) is set
   *  up once at start, so a live change would leave the router and the wiring disagreeing. */
  private val voiceMode: String by lazy { settings.voiceMode }
  val voice = VoiceRouter(scope, glasses, phoneSpeech, speaker, { voiceMode }, { settings.useMock })
  private val glassesLabel = { if (settings.useMock) "mock_rayban_meta" else "rayban_meta" }
  val capture = CaptureCoordinator(glasses, store, speaker, settings, QualityGate(thresholds), Ocr(), glassesLabel)
  val uploader = Uploader(store, settings)
  val jobs = JobController(scope, store, glasses, voice, capture, speaker, settings, parser, glassesLabel) { syncNow() }

  private val started = AtomicBoolean(false)
  private val _datReady = MutableStateFlow(false)
  /** UI must not touch Wearables.* (e.g. registrationState) before this is true. */
  val datReady: StateFlow<Boolean> = _datReady.asStateFlow()

  /** Upload now if we can (fast path); WorkManager retries later if not (durable path). */
  fun syncNow() {
    scope.launch { if (uploader.drain() == Uploader.Outcome.RETRY) SyncScheduler.kick(app) }
  }

  fun setUpMock() { if (_datReady.value) mock.setUp(liveSpeech = voiceMode != "phone") }

  /** Everything that needs runtime permissions. Idempotent; called from MainActivity. */
  fun startOnce() {
    if (!started.compareAndSet(false, true)) return
    Wearables.initialize(app).onFailure { e, _ -> Log.e("FieldCapture", "DAT init failed: ${e.description}") }
    _datReady.value = true
    // Glasses Speech is only attached when it can be used: never in phone mode on real glasses
    // (it would double-hear the tech); on the mock it carries chaos-panel text in phone mode.
    glasses.wantSpeech = voiceMode != "phone" || settings.useMock
    if (settings.useMock) mock.setUp(liveSpeech = voiceMode != "phone")
    FieldSessionService.start(app)       // from the foreground: allowed; keeps voice + uploads alive
    voice.start()
    jobs.startListening()
    jobs.restoreOpenJob()
    SyncScheduler.watchNetwork(app, scope, uploader)
    syncNow()                            // flush anything left from a previous session
    // A job ended by voice while the app is hidden: nothing left to listen for in the background.
    scope.launch {
      jobs.ui.map { it.jobId }.distinctUntilChanged().drop(1).collect { id ->
        if (id == null && !ProcessLifecycleOwner.get().lifecycle.currentState.isAtLeast(Lifecycle.State.STARTED)) {
          voice.setSuspended(true)
          FieldSessionService.stop(app)
        }
      }
    }
    ProcessLifecycleOwner.get().lifecycle.addObserver(object : DefaultLifecycleObserver {
      override fun onStart(owner: LifecycleOwner) {
        voice.setSuspended(false)
        FieldSessionService.start(app)   // visible again: allowed to (re)start the service
        jobs.onAppVisibility(true)
      }
      override fun onStop(owner: LifecycleOwner) {
        jobs.onAppVisibility(false)
        if (jobs.ui.value.jobId == null) {
          // No job open: no reason to keep a microphone live in the background.
          voice.setSuspended(true)
          FieldSessionService.stop(app)
        }
      }
    })
  }
}
