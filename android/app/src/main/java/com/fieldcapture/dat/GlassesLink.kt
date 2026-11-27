package com.fieldcapture.dat

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.graphics.Matrix
import android.os.SystemClock
import android.util.Log
import androidx.exifinterface.media.ExifInterface
import com.fieldcapture.voice.Transcript
import com.meta.wearable.dat.camera.Camera
import com.meta.wearable.dat.camera.addCamera
import com.meta.wearable.dat.camera.types.PhotoData
import com.meta.wearable.dat.camera.types.StreamConfiguration
import com.meta.wearable.dat.camera.types.StreamState
import com.meta.wearable.dat.camera.types.VideoQuality
import com.meta.wearable.dat.core.Wearables
import com.meta.wearable.dat.core.selectors.AutoDeviceSelector
import com.meta.wearable.dat.core.session.DeviceSession
import com.meta.wearable.dat.core.session.DeviceSessionState
import com.meta.wearable.dat.core.types.LinkState
import com.meta.wearable.dat.core.types.Permission
import com.meta.wearable.dat.core.types.PermissionStatus
import com.meta.wearable.dat.speech.Speech
import com.meta.wearable.dat.speech.addSpeech
import com.meta.wearable.dat.speech.types.SpeechState
import java.io.ByteArrayInputStream
import java.nio.ByteBuffer
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.Job
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asSharedFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.combine
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.flow.flatMapLatest
import kotlinx.coroutines.flow.flowOf
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull

/**
 * Owns the DAT DeviceSession for the length of a job and hides its lifecycle from the rest of
 * the app:
 *  - start / pause / resume / stop map onto the session (pause/resume need DAT 1.1). pause() and
 *    resume() only take effect in STARTED / PAUSED respectively, so a quick "pause ... resume" is
 *    reconciled when the device confirms PAUSED.
 *  - STOPPED is terminal in DAT, so an unexpected STOPPED (glasses folded, powered off, Bluetooth
 *    lost) means: log "disconnected", back off, wait for the device link, create a NEW session.
 *  - a session stuck in STARTING (seen on the mock, meta-wearables-dat-android#237) is stopped and
 *    retried after 15 s instead of hanging the walk-through.
 *  - a stream PAUSED by the device (cap-touch tap) is shown as paused, not as "connecting".
 *  - if the stream dies while the session lives, the session is recycled (bounded).
 *  - glasses Speech is attached after the first STREAMING frame (attaching at session STARTED can
 *    fail once with DEVICE_DISCONNECTED and never retry) and revived, a bounded number of times,
 *    when it stops on its own (known issue: recognition can stop after about a minute).
 *
 * Known limitation: this uses the raw (decoded) stream. DAT pauses a raw stream when the app leaves
 * the foreground, so the app must stay on screen during a walk-through (see docs/DECISIONS.md).
 */
class GlassesLink(private val scope: CoroutineScope) {
  val frames = FrameBuffer()

  private val _status = MutableStateFlow(LinkStatus())
  val status: StateFlow<LinkStatus> = _status.asStateFlow()
  private val _events = MutableSharedFlow<LinkEvent>(extraBufferCapacity = 64)
  val events: SharedFlow<LinkEvent> = _events.asSharedFlow()
  private val _transcripts = MutableSharedFlow<Transcript>(extraBufferCapacity = 16)
  val transcripts: SharedFlow<Transcript> = _transcripts.asSharedFlow()
  private val _speechListening = MutableStateFlow(false)
  val speechListening: StateFlow<Boolean> = _speechListening.asStateFlow()
  /** True while glasses Speech is being attached: the phone recogniser must let go of the mic. */
  private val _speechStarting = MutableStateFlow(false)
  val speechStarting: StateFlow<Boolean> = _speechStarting.asStateFlow()
  private val _preview = MutableStateFlow<Bitmap?>(null)
  val preview: StateFlow<Bitmap?> = _preview.asStateFlow()

  @Volatile private var session: DeviceSession? = null
  @Volatile private var camera: Camera? = null
  @Volatile private var speech: Speech? = null
  private val sessionJobs = mutableListOf<Job>()   // touched on Main only
  private var reconnectJob: Job? = null
  private var timeoutJob: Job? = null
  @Volatile private var wantRunning = false
  @Volatile private var userPaused = false
  @Volatile private var pendingPause = false
  @Volatile private var reconnecting = false
  @Volatile private var streaming = false
  @Volatile private var streamPaused = false
  @Volatile private var dropped = false
  private var lastSessionState: DeviceSessionState? = null
  private var attempt = 0
  private var lastPreviewMs = 0L
  private val streamRecycles = ArrayDeque<Long>()
  private val policy = ReconnectPolicy()

  /** Whether to attach glasses Speech (needs DAT MICROPHONE permission; experimental). */
  @Volatile var wantSpeech = true

  // ------------------------------------------------------------------ public API

  fun start() {
    if (wantRunning) return
    wantRunning = true
    userPaused = false
    pendingPause = false
    attempt = 0
    connect()
  }

  /** Ends the session now. Cleanup is immediate so a new start() can never inherit dead capabilities. */
  fun stop() {
    wantRunning = false
    reconnectJob?.cancel()
    timeoutJob?.cancel()
    session?.let { runCatching { it.stop() } }
    cleanupSession()
    reconnecting = false
    publish(sessionState = "STOPPED", streamState = "-")
  }

  fun pause() {
    userPaused = true
    pendingPause = true
    val s = session ?: return
    if (s.state.value == DeviceSessionState.STARTED) {
      s.pause()   // else: done on STARTED
      scope.launch {
        // a pause the device never confirms must not linger and auto-resume a later device pause
        delay(5_000)
        if (s === session && s.state.value == DeviceSessionState.STARTED) pendingPause = false
      }
    }
  }

  fun resume() {
    userPaused = false
    val s = session
    when {
      s == null -> { pendingPause = false; if (wantRunning && !reconnecting) connect() }
      s.state.value == DeviceSessionState.PAUSED -> { pendingPause = false; s.resume() }
      // STARTED with a pause still in flight: the PAUSED handler resumes it (see onSessionState)
      s.state.value == DeviceSessionState.STARTED -> Unit
      else -> pendingPause = false   // IDLE/STARTING: no pause was sent, nothing to undo
    }
  }

  /** "session" (DAT session paused: resume() works), "stream" (only the camera stream is paused:
   *  cap-touch tap or app hidden - DAT has no stream resume call), or null. */
  fun pausedBy(): String? = when {
    session?.state?.value == DeviceSessionState.PAUSED -> "session"
    streamPaused -> "stream"
    else -> null
  }

  /** Call after the user grants a glasses permission: attach whatever is still missing. */
  fun retryCapabilities() {
    val s = session ?: return
    if (s.state.value != DeviceSessionState.STARTED) return
    if (camera == null) attachCamera(s)
    if (wantSpeech && speech == null && streaming) attachSpeech(s)
  }

  fun isStreamingFresh(): Boolean = LinkRules.canCapture(_status.value.phase, frames.lastFrameAgeMs())

  /** In-stream photo (higher quality than a stream frame on real glasses). Null on failure. */
  suspend fun capturePhoto(timeoutMs: Long = 4_000): Bitmap? {
    val cam = camera ?: return null
    val res = withTimeoutOrNull(timeoutMs) { cam.stream.capturePhoto() }
    if (res == null) {
      Log.w(TAG, "capturePhoto timed out")
      return null
    }
    var photo: PhotoData? = null
    res.fold(
        onSuccess = { pd -> photo = pd },
        onFailure = { e, _ -> Log.w(TAG, "capturePhoto failed: ${e.description}") },
    )
    return when (val pd = photo) {
      is PhotoData.Bitmap -> pd.bitmap
      is PhotoData.HEIC -> withContext(Dispatchers.Default) { decodeWithOrientation(pd.data) }
      null -> null
    }
  }

  // ------------------------------------------------------------------ session lifecycle

  private fun connect() {
    reconnectJob?.cancel()
    session?.let { old ->            // never leave an old session (and its capabilities) behind
      runCatching { old.stop() }
      cleanupSession()
    }
    Wearables.createSession(AutoDeviceSelector()).fold(
        onSuccess = { s ->
          session = s
          dropped = false
          lastSessionState = null
          observe(s)          // subscribe before start() so no transition is missed
          s.start()
          armStartTimeout(s)
          publish()
        },
        onFailure = { e, _ ->
          setError("createSession: ${e.description}")
          scheduleReconnect("could not create session")
        },
    )
  }

  private fun observe(s: DeviceSession) {
    sessionJobs += scope.launch { s.state.collect { st -> onSessionState(s, st) } }
    sessionJobs += scope.launch {
      s.errors.collect { e ->
        setError(e.description)
        _events.tryEmit(LinkEvent("session_error", e.description))
      }
    }
  }

  private fun onSessionState(s: DeviceSession, st: DeviceSessionState) {
    if (s !== session) return
    val prev = lastSessionState
    lastSessionState = st
    when (st) {
      DeviceSessionState.STARTING -> if (timeoutJob?.isActive != true) armStartTimeout(s) // also internal reconnects
      DeviceSessionState.STARTED -> {
        timeoutJob?.cancel()
        pendingPause = userPaused     // only a pause we are about to send can be "in flight"
        if (userPaused) s.pause()     // tech said pause while we were (re)connecting
        if (camera == null) attachCamera(s)
        if (prev == DeviceSessionState.PAUSED) _events.tryEmit(LinkEvent("resumed", "session"))
      }
      DeviceSessionState.PAUSED -> when {
        userPaused -> { pendingPause = false; _events.tryEmit(LinkEvent("paused", "by tech")) }
        pendingPause -> { pendingPause = false; s.resume() }   // tech said resume before PAUSED landed
        else -> _events.tryEmit(LinkEvent("paused", "by device (tap / hinge / thermal)"))
      }
      DeviceSessionState.STOPPED -> scope.launch { handleStopped(s) }
      else -> Unit
    }
    publish(sessionState = st.name)
  }

  private fun handleStopped(s: DeviceSession) {
    if (s !== session || dropped) return
    dropped = true
    cleanupSession()
    if (LinkRules.shouldReconnect(stoppedSession = true, wantRunning = wantRunning)) {
      _events.tryEmit(LinkEvent("disconnected", _status.value.lastError ?: "session stopped"))
      scheduleReconnect("session stopped")
    } else {
      reconnecting = false
      publish(sessionState = "STOPPED")
    }
  }

  private fun armStartTimeout(s: DeviceSession) {
    timeoutJob?.cancel()
    timeoutJob = scope.launch {
      delay(START_TIMEOUT_MS)
      val st = s.state.value
      if (s === session && (st == DeviceSessionState.IDLE || st == DeviceSessionState.STARTING)) {
        setError("session stuck in $st for ${START_TIMEOUT_MS / 1000}s - retrying")
        runCatching { s.stop() }
        delay(3_000)
        if (s === session && s.state.value != DeviceSessionState.STOPPED) handleStopped(s) // force
      }
    }
  }

  @OptIn(ExperimentalCoroutinesApi::class)
  private suspend fun waitForConnectedDevice(timeoutMs: Long) {
    withTimeoutOrNull(timeoutMs) {
      Wearables.devices.flatMapLatest { ids ->
        val flows = ids.mapNotNull { Wearables.devicesMetadata[it] }
        if (flows.isEmpty()) flowOf(false)
        else combine(flows) { arr -> arr.any { it.linkState == LinkState.CONNECTED } }
      }.first { it }
    }
  }

  private fun scheduleReconnect(reason: String) {
    if (!wantRunning) return
    reconnecting = true
    attempt += 1
    val wait = policy.delayFor(attempt)
    publish(detail = "$reason - retry $attempt in ${wait / 1000}s")
    reconnectJob?.cancel()
    reconnectJob = scope.launch {
      delay(wait)
      waitForConnectedDevice(10_000)
      if (wantRunning) connect()
    }
  }

  private fun cleanupSession() {
    timeoutJob?.cancel()
    val jobs = sessionJobs.toList()
    sessionJobs.clear()
    camera = null
    speech = null
    session = null
    streaming = false
    streamPaused = false
    _speechListening.value = false
    _speechStarting.value = false
    frames.clear()
    jobs.forEach { it.cancel() }
  }

  // ------------------------------------------------------------------ capabilities

  /** Permission check that tells "denied" apart from "couldn't ask yet" (retries the latter). */
  private suspend fun permission(p: Permission): Boolean? {
    repeat(3) { i ->
      var status: PermissionStatus? = null
      var failed: String? = null
      Wearables.checkPermissionStatus(p).fold(
          onSuccess = { status = it },
          onFailure = { e, _ -> failed = e.description },
      )
      if (status != null) return status == PermissionStatus.Granted
      Log.w(TAG, "permission check $p failed (${failed}); retry ${i + 1}")
      delay(1_000)
    }
    return null
  }

  private fun attachCamera(s: DeviceSession) {
    sessionJobs += scope.launch {
      when (permission(Permission.CAMERA)) {
        false -> {
          setError("Glasses camera permission not granted - tap 'Grant glasses camera'")
          _events.tryEmit(LinkEvent("permission_missing", "camera"))
          return@launch
        }
        null -> {
          setError("Could not read glasses camera permission - will retry on reconnect")
          return@launch
        }
        true -> Unit
      }
      if (s !== session || camera != null) return@launch
      s.addCamera(StreamConfiguration(videoQuality = VideoQuality.HIGH, frameRate = 15)).fold(
          onSuccess = { cam ->
            camera = cam
            observeStream(s, cam)
            cam.stream.start().onFailure { e, _ -> setError("stream start: ${e.description}") }
          },
          onFailure = { e, _ -> setError("addCamera: ${e.description}") },
      )
    }
  }

  private fun observeStream(s: DeviceSession, cam: Camera) {
    sessionJobs += scope.launch(Dispatchers.Default) {
      cam.stream.videoStream.collect { f ->
        if (f.isCompressed) return@collect
        frames.push(f.buffer, f.width, f.height)
        val now = SystemClock.elapsedRealtime()
        if (now - lastPreviewMs > 300) {
          lastPreviewMs = now
          frames.latest()?.let { slot -> FrameBuffer.preview(slot)?.let { _preview.value = it } }
        }
      }
    }
    sessionJobs += scope.launch {
      var wasActive = false
      cam.stream.state.collect { st ->
        when (st) {
          StreamState.STREAMING -> {
            if (!streaming) {
              when {
                streamPaused -> _events.tryEmit(LinkEvent("resumed", "stream"))
                reconnecting || attempt > 0 -> _events.tryEmit(LinkEvent("reconnected", "after $attempt attempt(s)"))
                else -> _events.tryEmit(LinkEvent("streaming"))
              }
              reconnecting = false
              attempt = 0
              streamPaused = false
              if (wantSpeech && speech == null) attachSpeech(s)
            }
            streaming = true
            wasActive = true
          }
          StreamState.PAUSED -> {
            streaming = false
            if (!streamPaused) {
              streamPaused = true
              _events.tryEmit(LinkEvent("paused", "stream paused (cap-touch tap, or app left the screen)"))
            }
          }
          StreamState.STOPPED, StreamState.CLOSED -> {
            streaming = false
            if (wasActive) {
              wasActive = false
              maybeRecycle(s, st.name)
            }
          }
          else -> streaming = false
        }
        publish(streamState = st.name)
      }
    }
    sessionJobs += scope.launch {
      cam.stream.errorStream.collect { e ->
        setError("stream: ${e.description}")
        _events.tryEmit(LinkEvent("stream_error", e.toString()))
      }
    }
  }

  /** Stream died under a live session (e.g. cap-touch tap-and-hold): recycle, but not in a loop. */
  private fun maybeRecycle(s: DeviceSession, why: String) {
    scope.launch {
      delay(2_000)  // a pause or a stop the tech asked for may be landing right now
      if (s !== session || !wantRunning || userPaused || streaming) return@launch
      if (s.state.value != DeviceSessionState.STARTED) return@launch
      val now = SystemClock.elapsedRealtime()
      while (streamRecycles.isNotEmpty() && now - streamRecycles.first() > 120_000) streamRecycles.removeFirst()
      if (streamRecycles.size >= 3) {
        setError("stream keeps stopping ($why) - not recycling again; end and restart the job")
        return@launch
      }
      streamRecycles.addLast(now)
      _events.tryEmit(LinkEvent("stream_lost", why))
      runCatching { s.stop() }   // STOPPED -> handleStopped -> reconnect with a fresh session
    }
  }

  private fun attachSpeech(s: DeviceSession) {
    if (_speechStarting.value || speech != null) return
    _speechStarting.value = true
    sessionJobs += scope.launch {
      val granted = permission(Permission.MICROPHONE) == true
      if (!granted || s !== session || speech != null) {
        _speechStarting.value = false
        publish(speechState = if (!granted) "no_permission" else "-")
        return@launch
      }
      delay(800)  // let the phone recogniser release the mic first (VoiceRouter watches speechStarting)
      s.addSpeech().fold(
          onSuccess = { sp ->
            speech = sp
            var started = false
            var sawStarting = false
            var startedAt = 0L
            val revivals = ArrayDeque<Long>()   // only QUICK stops (< 30 s after STARTED) are counted
            sessionJobs += scope.launch {
              sp.transcriptions.collect { r ->
                if (r != null && r.isFinal && r.text.isNotBlank()) {
                  _transcripts.tryEmit(Transcript(r.text, true, r.confidence.takeIf { it >= 0f }, "glasses_speech"))
                }
              }
            }
            sessionJobs += scope.launch {
              sp.state.collect { st ->
                _speechListening.value = st == SpeechState.STARTED
                publish(speechState = st.name)
                when (st) {
                  SpeechState.STARTING -> sawStarting = true
                  SpeechState.STARTED -> { started = true; startedAt = SystemClock.elapsedRealtime(); _speechStarting.value = false }
                  SpeechState.STOPPED -> if (s === session && speech === sp) {
                    if (started) {
                      // was listening and stopped on its own (~1 min known issue): revive, but
                      // with at most MAX_SPEECH_REVIVALS quick (< 30 s) restarts per 10 minutes
                      started = false
                      sawStarting = false
                      val now = SystemClock.elapsedRealtime()
                      // The known ~1 min stop is normal: restart it forever. Only stops that come
                      // soon after starting (a recogniser that can't stay up) count toward the cap.
                      if (now - startedAt < 30_000) revivals.addLast(now) else revivals.clear()
                      while (revivals.isNotEmpty() && now - revivals.first() > 600_000) revivals.removeFirst()
                      if (revivals.size <= MAX_SPEECH_REVIVALS) {
                        _speechStarting.value = true     // keep the phone recogniser off the mic
                        delay(500)
                        if (s === session && speech === sp) startSpeech(sp, { started }) else _speechStarting.value = false
                      } else {
                        setError("glasses speech keeps stopping - using phone mic")
                        _speechStarting.value = false
                      }
                    } else if (sawStarting) {
                      // tried to start and never got there (device gone, UNAVAILABLE, mock ASR failed)
                      sawStarting = false
                      _speechStarting.value = false
                      setError("glasses speech did not start - using phone mic")
                    }
                  }
                  else -> Unit
                }
              }
            }
            sessionJobs += scope.launch {
              sp.errors.collect { e ->
                if (e != null) {
                  setError("speech: ${e.description}")
                  if (!started) _speechStarting.value = false
                }
              }
            }
            startSpeech(sp, { started })
          },
          onFailure = { e, _ ->
            _speechStarting.value = false
            publish(speechState = "unavailable: ${e.description}")
          },
      )
    }
  }

  /** start() + a watchdog: if Speech isn't listening within 6 s, hand the mic back to the phone. */
  private fun startSpeech(sp: Speech, isStarted: () -> Boolean) {
    sp.start().onFailure { e, _ ->
      setError("speech start: ${e.description}")
      _speechStarting.value = false
    }
    sessionJobs += scope.launch {
      delay(6_000)
      if (speech === sp && !isStarted()) _speechStarting.value = false
    }
  }

  // ------------------------------------------------------------------ status

  private fun setError(msg: String) {
    Log.w(TAG, msg)
    _status.value = _status.value.copy(lastError = msg)
  }

  private fun publish(sessionState: String? = null, streamState: String? = null, detail: String? = null, speechState: String? = null) {
    val cur = _status.value
    val ss = sessionState ?: session?.state?.value?.name ?: if (session == null) "-" else cur.sessionState
    val mapped = runCatching { LinkRules.Session.valueOf(ss) }.getOrNull()
    val phase = LinkRules.phase(if (session == null) null else mapped, streaming, wantRunning, reconnecting, streamPaused)
    _status.value = cur.copy(
        phase = phase,
        sessionState = ss,
        streamState = streamState ?: if (camera == null) "-" else cur.streamState,
        detail = detail ?: when (phase) {
          LinkPhase.PAUSED -> if (userPaused) "paused by tech" else "paused by glasses"
          LinkPhase.RECONNECTING -> cur.detail
          else -> ""
        },
        attempt = attempt,
        fps = frames.fps(),
        speechState = speechState ?: cur.speechState,
    )
  }

  private fun decodeWithOrientation(data: ByteBuffer): Bitmap? {
    val buf = data.duplicate().apply { rewind() }
    val bytes = ByteArray(buf.remaining()).also { buf.get(it) }
    val bmp = BitmapFactory.decodeByteArray(bytes, 0, bytes.size) ?: return null
    val deg = when (ExifInterface(ByteArrayInputStream(bytes)).getAttributeInt(ExifInterface.TAG_ORIENTATION, 1)) {
      ExifInterface.ORIENTATION_ROTATE_90 -> 90f
      ExifInterface.ORIENTATION_ROTATE_180 -> 180f
      ExifInterface.ORIENTATION_ROTATE_270 -> 270f
      else -> 0f
    }
    if (deg == 0f) return bmp
    return Bitmap.createBitmap(bmp, 0, 0, bmp.width, bmp.height, Matrix().apply { postRotate(deg) }, true)
  }

  companion object {
    private const val TAG = "FcGlassesLink"
    const val START_TIMEOUT_MS = 15_000L
    const val MAX_SPEECH_REVIVALS = 5
  }
}
