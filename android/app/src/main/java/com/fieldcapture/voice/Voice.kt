package com.fieldcapture.voice

import android.content.Context
import android.content.Intent
import android.os.Bundle
import android.os.Handler
import android.os.Looper
import android.os.SystemClock
import android.speech.RecognitionListener
import android.speech.RecognizerIntent
import android.speech.SpeechRecognizer
import android.util.Log
import com.fieldcapture.dat.GlassesLink
import com.fieldcapture.feedback.Speaker
import java.util.concurrent.atomic.AtomicBoolean
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.flow.MutableSharedFlow
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.SharedFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asSharedFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch

/** A final transcript. [startedAtMs] (elapsedRealtime) is when the utterance began, if known. */
data class Transcript(
    val text: String,
    val isFinal: Boolean,
    val confidence: Float?,
    val source: String,
    val startedAtMs: Long? = null,
)

/**
 * Phone microphone fallback: Android's on-device recogniser in a restart loop.
 *
 * Why a fallback exists at all: the glasses mic reaches the phone either as Bluetooth HFP audio or
 * as DAT Speech text. Mock Device Kit has no real audio path (no PCM frames, no HFP device); its
 * Speech capability can only relay *the phone's* recogniser or injected text. So on the mock, the
 * tech's voice is always physically captured by the phone mic - we just choose which pipeline
 * carries it. On-device recognition is preferred so commands still work with no signal.
 * All recogniser calls happen on the main thread (SpeechRecognizer requirement).
 */
class PhoneSpeechInput(private val context: Context) {
  private val main = Handler(Looper.getMainLooper())
  private var recognizer: SpeechRecognizer? = null
  private var running = false
  private var generation = 0          // bumps on stop(): stale delayed callbacks become no-ops
  private var onDevice = true
  private var utteranceStart: Long? = null
  private val _out = MutableSharedFlow<Transcript>(extraBufferCapacity = 16)
  val transcripts: SharedFlow<Transcript> = _out.asSharedFlow()
  private val _state = MutableStateFlow("stopped")
  val state: StateFlow<String> = _state.asStateFlow()

  fun start() {
    main.post {
      if (running) return@post
      running = true
      create()
      listen()
    }
  }

  fun stop() {
    main.post {
      running = false
      generation++
      recognizer?.destroy()
      recognizer = null
      _state.value = "stopped"
    }
  }

  private fun later(delayMs: Long, block: () -> Unit) {
    val gen = generation
    main.postDelayed({ if (running && gen == generation) block() }, delayMs)
  }

  private fun create() {
    recognizer?.destroy()
    onDevice = onDevice && SpeechRecognizer.isOnDeviceRecognitionAvailable(context)
    recognizer = (if (onDevice) SpeechRecognizer.createOnDeviceSpeechRecognizer(context)
    else SpeechRecognizer.createSpeechRecognizer(context)).apply { setRecognitionListener(listener) }
    _state.value = if (onDevice) "on-device" else "system (may need network)"
  }

  private fun listen() {
    if (!running) return
    utteranceStart = null
    val intent = Intent(RecognizerIntent.ACTION_RECOGNIZE_SPEECH).apply {
      putExtra(RecognizerIntent.EXTRA_LANGUAGE_MODEL, RecognizerIntent.LANGUAGE_MODEL_FREE_FORM)
      putExtra(RecognizerIntent.EXTRA_PREFER_OFFLINE, true)
      putExtra(RecognizerIntent.EXTRA_MAX_RESULTS, 1)
      putExtra(RecognizerIntent.EXTRA_PARTIAL_RESULTS, false)
      // notes are sentences: allow a short pause mid-sentence before ending the utterance
      putExtra(RecognizerIntent.EXTRA_SPEECH_INPUT_COMPLETE_SILENCE_LENGTH_MILLIS, 1500L)
    }
    try {
      recognizer?.startListening(intent)
    } catch (e: Exception) {
      Log.w(TAG, "startListening failed", e)
      later(800) { listen() }
    }
  }

  private fun recreate(delayMs: Long) = later(delayMs) { create(); listen() }

  private val listener = object : RecognitionListener {
    override fun onBeginningOfSpeech() { utteranceStart = SystemClock.elapsedRealtime() }

    override fun onResults(results: Bundle) {
      val texts = results.getStringArrayList(SpeechRecognizer.RESULTS_RECOGNITION)
      val conf = results.getFloatArray(SpeechRecognizer.CONFIDENCE_SCORES)
      texts?.firstOrNull()?.takeIf { it.isNotBlank() }?.let {
        _out.tryEmit(Transcript(it, true, conf?.firstOrNull()?.takeIf { c -> c >= 0f }, "phone_speech", utteranceStart))
      }
      later(100) { listen() }
    }

    override fun onError(error: Int) {
      when (error) {
        SpeechRecognizer.ERROR_NO_MATCH, SpeechRecognizer.ERROR_SPEECH_TIMEOUT -> later(100) { listen() }
        SpeechRecognizer.ERROR_RECOGNIZER_BUSY, SpeechRecognizer.ERROR_CLIENT -> recreate(600)
        SpeechRecognizer.ERROR_LANGUAGE_NOT_SUPPORTED, SpeechRecognizer.ERROR_LANGUAGE_UNAVAILABLE -> {
          Log.w(TAG, "on-device language pack unavailable; falling back to system recogniser")
          onDevice = false
          recreate(300)
        }
        SpeechRecognizer.ERROR_INSUFFICIENT_PERMISSIONS -> { _state.value = "no RECORD_AUDIO permission"; running = false }
        SpeechRecognizer.ERROR_NETWORK, SpeechRecognizer.ERROR_NETWORK_TIMEOUT, SpeechRecognizer.ERROR_SERVER -> {
          _state.value = "offline - recogniser needs network"
          later(3_000) { listen() }
        }
        SpeechRecognizer.ERROR_SERVER_DISCONNECTED, SpeechRecognizer.ERROR_TOO_MANY_REQUESTS -> recreate(1_500)
        else -> recreate(800)
      }
    }

    override fun onReadyForSpeech(params: Bundle?) = Unit
    override fun onRmsChanged(rmsdB: Float) = Unit
    override fun onBufferReceived(buffer: ByteArray?) = Unit
    override fun onEndOfSpeech() = Unit
    override fun onPartialResults(partialResults: Bundle?) = Unit
    override fun onEvent(eventType: Int, params: Bundle?) = Unit
  }

  companion object { private const val TAG = "FcPhoneSpeech" }
}

/**
 * Picks the voice source and merges it into one stream of final transcripts.
 *  auto    : glasses Speech when it is listening (or being attached); phone recogniser otherwise.
 *            Never both: they would fight over the mic and double-fire commands.
 *  glasses : glasses Speech only        phone : phone recogniser only
 * With the mock in phone mode, glasses-Speech transcripts can only be text typed into the chaos
 * panel (the mock's speech source is INJECTED then), so those are forwarded too.
 * An utterance that began while the app was talking is dropped as echo (see Speaker); the tech
 * can't barge in over a prompt, but a reply after the prompt is always heard.
 */
class VoiceRouter(
    private val scope: CoroutineScope,
    private val glasses: GlassesLink,
    private val phone: PhoneSpeechInput,
    private val speaker: Speaker,
    private val mode: () -> String,
    private val isMock: () -> Boolean,
) {
  private val _out = MutableSharedFlow<Transcript>(extraBufferCapacity = 16)
  val transcripts: SharedFlow<Transcript> = _out.asSharedFlow()
  private val _active = MutableStateFlow("none")
  val activeSource: StateFlow<String> = _active.asStateFlow()
  private val started = AtomicBoolean(false)
  @Volatile private var suspended = false

  /** Stop listening entirely (app hidden with no job open: no background microphone). */
  fun setSuspended(value: Boolean) { suspended = value }

  fun start() {
    if (!started.compareAndSet(false, true)) return   // app-scoped: never start twice
    scope.launch {
      glasses.transcripts.collect {
        val injected = isMock() && mode() == "phone"
        if (!suspended && (_active.value == "glasses_speech" || injected)) forward(it)
      }
    }
    scope.launch { phone.transcripts.collect { if (_active.value == "phone_speech") forward(it) } }
    scope.launch {
      while (true) {
        val m = mode()
        val glassesUp = glasses.speechListening.value || glasses.speechStarting.value
        val want = when {
          suspended -> "none"
          m == "glasses" -> "glasses_speech"
          m == "phone" -> "phone_speech"
          else -> if (glassesUp) "glasses_speech" else "phone_speech"
        }
        if (want != _active.value) {
          _active.value = want
          if (want == "phone_speech") phone.start() else phone.stop()
        }
        delay(250)
      }
    }
  }

  private fun forward(t: Transcript) {
    val now = SystemClock.elapsedRealtime()
    val echo = if (t.startedAtMs != null) {
      speaker.wasSpeakingAt(t.startedAtMs)                       // began over our own prompt
    } else {
      speaker.isSpeaking() || speaker.spokeSince(now - GLASSES_ECHO_WINDOW_MS)
    }
    if (echo) {
      Log.i("FcVoice", "dropped (started over our own prompt - say it again after the prompt): ${t.text}")
      return
    }
    _out.tryEmit(t)
  }

  companion object { private const val GLASSES_ECHO_WINDOW_MS = 800L }
}
