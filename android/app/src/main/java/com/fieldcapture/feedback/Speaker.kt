package com.fieldcapture.feedback

import android.content.Context
import android.media.AudioManager
import android.media.ToneGenerator
import android.os.SystemClock
import android.speech.tts.TextToSpeech
import android.speech.tts.UtteranceProgressListener
import java.util.Locale
import java.util.concurrent.ConcurrentHashMap
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow

/**
 * Short spoken feedback + earcons. On real glasses this plays through the glasses' open-ear
 * speakers (Bluetooth A2DP); on the mock it plays on the phone.
 * Prompts are kept to a few words: the tech hears them while moving, often in noise.
 *
 * "Is the app talking?" is tracked as a set of in-flight utterance ids, cleared by onDone, onError
 * AND onStop - QUEUE_FLUSH (used for retake prompts) ends utterances via onStop, not onDone.
 *
 * Echo (the mic hearing our own prompt), two layers:
 *  1. VoiceRouter drops an utterance that STARTED while a prompt was playing (phone recogniser:
 *     measured start) or that ARRIVED during / just after one (glasses Speech: no start time).
 *     A reply spoken after the prompt ends ("Say resume job." -> "resume job") is kept.
 *  2. No prompt sentence, whole or trailing, parses as a command (CommandParserTest), so even an
 *     echo that slips through can't trigger an action.
 */
class Speaker(context: Context) {
  private val active = ConcurrentHashMap.newKeySet<String>()
  @Volatile private var lastSpeechEndMs = 0L
  @Volatile private var lastSpeechStartMs = 0L
  private val tones = runCatching { ToneGenerator(AudioManager.STREAM_MUSIC, 80) }.getOrNull()
  private val _last = MutableStateFlow("")
  val lastSpoken: StateFlow<String> = _last.asStateFlow()
  @Volatile private var ready = false
  private val pending = ArrayList<String>()   // said before the TTS engine finished initialising
  private var seq = 0L
  private val played = ArrayDeque<LongArray>()   // [start, end] of recent utterances (elapsedRealtime)
  @Volatile private var currentStart = 0L
  private val tts: TextToSpeech = TextToSpeech(context.applicationContext) { status ->
    ready = status == TextToSpeech.SUCCESS
    if (ready) {
      tts.language = Locale.US
      tts.setSpeechRate(1.1f)
      val queued = synchronized(pending) { pending.toList().also { pending.clear() } }
      queued.forEach { speakNow(it, false) }
    }
  }

  init {
    tts.setOnUtteranceProgressListener(object : UtteranceProgressListener() {
      override fun onStart(utteranceId: String?) {
        utteranceId?.let { active += it }
        lastSpeechStartMs = SystemClock.elapsedRealtime()
        currentStart = lastSpeechStartMs
      }
      override fun onDone(utteranceId: String?) = end(utteranceId)
      @Deprecated("deprecated in API") override fun onError(utteranceId: String?) = end(utteranceId)
      override fun onError(utteranceId: String?, errorCode: Int) = end(utteranceId)
      override fun onStop(utteranceId: String?, interrupted: Boolean) = end(utteranceId)
      private fun end(id: String?) {
        id?.let { active -= it }
        val now = SystemClock.elapsedRealtime()
        lastSpeechEndMs = now
        synchronized(played) {
          played.addLast(longArrayOf(currentStart, now))
          while (played.size > 20) played.removeFirst()
        }
      }
    })
  }

  /** [interrupt] = drop anything queued (retake prompts must not wait behind older chatter). */
  fun say(text: String, interrupt: Boolean = false) {
    _last.value = text
    if (!ready) {
      synchronized(pending) { if (interrupt) pending.clear(); pending += text }
      return
    }
    speakNow(text, interrupt)
  }

  private fun speakNow(text: String, interrupt: Boolean) {
    if (interrupt) active.clear()   // the flushed ones will report onStop; don't wait for it
    tts.speak(text, if (interrupt) TextToSpeech.QUEUE_FLUSH else TextToSpeech.QUEUE_ADD, null, "fc-${seq++}")
  }

  fun shutter() = tones?.startTone(ToneGenerator.TONE_PROP_BEEP, 80)
  fun success() = tones?.startTone(ToneGenerator.TONE_PROP_ACK, 120)
  fun problem() = tones?.startTone(ToneGenerator.TONE_PROP_NACK, 200)

  fun isSpeaking(): Boolean = active.isNotEmpty() || (ready && tts.isSpeaking)

  /** Did the app make any sound at or after [elapsedMs]? (diagnostics) */
  fun spokeSince(elapsedMs: Long): Boolean = isSpeaking() || lastSpeechEndMs >= elapsedMs

  /** Was a prompt playing at [t] (elapsedRealtime)? Used to drop utterances that began over our own voice. */
  fun wasSpeakingAt(t: Long, marginMs: Long = 150): Boolean {
    if (isSpeaking() && currentStart <= t + marginMs) return true
    return synchronized(played) { played.any { (it[0] - marginMs) <= t && t <= (it[1] + marginMs) } }
  }

  fun shutdown() { tts.shutdown(); tones?.release() }
}
