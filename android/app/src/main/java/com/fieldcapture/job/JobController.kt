package com.fieldcapture.job

import android.os.Build
import android.util.Log
import com.fieldcapture.BuildConfig
import com.fieldcapture.capture.CaptureCoordinator
import com.fieldcapture.dat.GlassesLink
import com.fieldcapture.dat.LinkEvent
import com.fieldcapture.data.CaptureMeta
import com.fieldcapture.data.CommandInfo
import com.fieldcapture.data.ContextInfo
import com.fieldcapture.data.JobStore
import com.fieldcapture.feedback.Speaker
import com.fieldcapture.settings.AppSettings
import com.fieldcapture.voice.Command
import com.fieldcapture.voice.CommandParser
import com.fieldcapture.voice.Transcript
import com.fieldcapture.voice.VoiceRouter
import java.util.concurrent.atomic.AtomicBoolean
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.ExperimentalCoroutinesApi
import kotlinx.coroutines.Job
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.flow.update
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

enum class JobPhase { NO_JOB, ACTIVE, PAUSED }

data class JobUi(
    val jobId: String? = null,
    val phase: JobPhase = JobPhase.NO_JOB,
    val accepted: Int = 0,
    val rejected: Int = 0,
    val notes: Int = 0,
    val lastHeard: String = "",
    val lastHeardSource: String = "",
    val lastAction: String = "Say \"start job\" or \"capture nameplate\"",
    val lastRoom: String? = null,
    val log: List<String> = emptyList(),
)

/** Turns what the tech says into job actions. Single place where commands are dispatched. */
class JobController(
    private val scope: CoroutineScope,
    private val store: JobStore,
    private val glasses: GlassesLink,
    private val voice: VoiceRouter,
    private val capture: CaptureCoordinator,
    private val speaker: Speaker,
    private val settings: AppSettings,
    private val parser: CommandParser,
    private val glassesLabel: () -> String,
    private val syncNow: () -> Unit,
) {
  private val _ui = MutableStateFlow(JobUi())
  val ui: StateFlow<JobUi> = _ui.asStateFlow()
  private val listening = AtomicBoolean(false)
  /** One writer for all job-store writes from here: they land in the order they were issued. */
  @OptIn(ExperimentalCoroutinesApi::class)
  private val writer = Dispatchers.IO.limitedParallelism(1)
  private var captureJob: Job? = null
  @Volatile private var ending = false

  /** App-scoped collectors; safe to call again after an Activity is recreated. */
  fun startListening() {
    if (!listening.compareAndSet(false, true)) return
    // Every item is guarded: one bad transcript or a full disk must not stop voice control for good.
    scope.launch { voice.transcripts.collect { t -> guard("transcript") { onTranscript(t) } } }
    scope.launch { glasses.events.collect { e -> guard("link event") { onLinkEvent(e) } } }
    scope.launch {
      voice.activeSource.collect { src ->
        _ui.value.jobId?.let { id -> io { store.updateJob(id) { it.copy(voiceSource = src) } }; event(id, "voice_source", src) }
      }
    }
  }

  /** After a crash / process kill mid-walk the open job is resumed, not lost. */
  fun restoreOpenJob() {
    if (_ui.value.jobId != null) return
    val job = store.openJob() ?: return
    val metas = store.captureMetas(job.jobId)
    _ui.update {
      it.copy(jobId = job.jobId, phase = JobPhase.ACTIVE, accepted = metas.count { m -> m.status == "accepted" && m.type != "note" },
          rejected = metas.count { m -> m.status == "rejected" }, notes = metas.count { m -> m.type == "note" },
          lastRoom = metas.lastOrNull { m -> m.command.slots["room"] != null }?.command?.slots?.get("room"),
          lastAction = "Resumed open job")
    }
    event(job.jobId, "job_restored", "app restarted mid-job")
    glasses.start()
    speaker.say("Resuming your open job.")
  }

  /** The raw glasses stream pauses when the app is not on screen (DAT behaviour): tell the tech. */
  fun onAppVisibility(visible: Boolean) {
    val id = _ui.value.jobId ?: return
    event(id, if (visible) "app_foreground" else "app_background")
    if (!visible) speaker.say("Keep FieldCapture on screen. The glasses camera pauses when it is hidden.", interrupt = true)
  }

  fun onTranscript(t: Transcript) {
    val parsed = parser.parse(t.text)
    _ui.update { it.copy(lastHeard = t.text, lastHeardSource = t.source) }
    if (parsed.command is Command.Unknown) return
    log("heard [${t.source}] \"${t.text}\" -> ${parsed.command::class.simpleName}")
    handle(parsed.command, t)
  }

  /** Also used by the on-screen buttons (gloves off, very loud room). */
  fun handle(cmd: Command, t: Transcript = Transcript(buttonPhrase(cmd), true, null, "button")) {
    if (ending) return speaker.say("Saving the job. One moment.")
    when (cmd) {
      Command.StartJob -> if (_ui.value.jobId != null) speaker.say("Job already running.") else startJob()
      Command.EndJob -> if (_ui.value.jobId == null) speaker.say("No job running.") else endJob()
      Command.PauseJob -> pauseJob()
      Command.ResumeJob -> resumeJob()
      Command.Retake -> if (!capture.decide(CaptureCoordinator.Decision.RETAKE)) speaker.say("No photo is waiting.")
      Command.Keep -> if (!capture.decide(CaptureCoordinator.Decision.KEEP)) speaker.say("No photo is waiting.")
      Command.Status -> status()
      Command.CaptureNameplate -> captureImage("nameplate", t, emptyMap(), emptyMap())
      is Command.CaptureDamage -> {
        var room = cmd.room
        var roomConf = cmd.roomConfidence
        var roomSource = if (t.source == "button") "button" else "voice"
        if (room == null && _ui.value.lastRoom != null) {
          room = _ui.value.lastRoom; roomConf = 0.6f; roomSource = "previous capture"
        }
        val slots = mapOf("room" to room, "surface" to cmd.surface, "surface_category" to cmd.surfaceCategory,
            "room_source" to roomSource, "unparsed" to cmd.unparsed.ifBlank { null })
        val conf = mapOf("room" to roomConf, "surface" to cmd.surfaceConfidence)
        captureImage("damage", t, slots, conf)
      }
      is Command.Note -> saveNote(cmd.text, t)
      Command.EmptyNote -> speaker.say("Say note, then the note.")
      is Command.Unknown -> Unit
    }
  }

  private fun buttonPhrase(cmd: Command): String = when (cmd) {
    Command.CaptureNameplate -> "[button] capture nameplate"
    is Command.CaptureDamage -> "[button] capture damage"
    Command.StartJob -> "[button] start job"
    Command.EndJob -> "[button] end job"
    Command.PauseJob -> "[button] pause job"
    Command.ResumeJob -> "[button] resume job"
    Command.Keep -> "[button] keep it"
    else -> "[button]"
  }

  private fun ensureJob(): String? {
    if (_ui.value.phase == JobPhase.PAUSED) {
      speaker.say("Job is paused. Say resume job.", interrupt = true)
      return null
    }
    return _ui.value.jobId ?: startJob(announce = false)
  }

  private fun startJob(announce: Boolean = true): String? {
    val job = try {
      store.createJob(settings.techId, null)
    } catch (e: Exception) {
      Log.e(TAG, "could not create job", e)
      speaker.say("Could not start the job. Phone storage problem.", interrupt = true)
      return null
    }
    event(job.jobId, "job_started")
    _ui.update { JobUi(jobId = job.jobId, phase = JobPhase.ACTIVE, lastAction = "Job started", lastHeard = it.lastHeard, log = it.log) }
    glasses.start()
    if (announce) speaker.say("Job started.")
    return job.jobId
  }

  private fun pauseJob() {
    val id = _ui.value.jobId ?: return speaker.say("No job running.")
    if (_ui.value.phase == JobPhase.PAUSED) return
    event(id, "pause_requested", "by tech")
    glasses.pause()
    _ui.update { it.copy(phase = JobPhase.PAUSED, lastAction = "Paused") }
    speaker.say("Paused.")
  }

  /**
   * Resumes a job the tech paused, or a SESSION the glasses paused on their own. A stream-only pause
   * (cap-touch tap, app hidden) can't be resumed from the app - DAT has no stream resume - so we say
   * what to do instead of claiming success.
   */
  private fun resumeJob() {
    val id = _ui.value.jobId ?: return speaker.say("No job running.")
    val pausedBy = glasses.pausedBy()
    if (_ui.value.phase != JobPhase.PAUSED && pausedBy == null) return speaker.say("Already running.")
    event(id, "resume_requested", "by tech")
    _ui.update { it.copy(phase = JobPhase.ACTIVE, lastAction = "Resumed") }
    glasses.resume()   // always: clears the tech's pause even if only the stream is paused right now
    if (pausedBy == "stream") {
      speaker.say("Camera is paused on the glasses. Tap the glasses, and keep the app on screen.")
    } else {
      speaker.say("Resumed.")
    }
  }

  private fun endJob() {
    val id = _ui.value.jobId ?: return
    ending = true
    scope.launch {
      try {
        // A capture still in its retake loop would otherwise be saved after the manifest.
        capture.finishNow()
        captureJob?.join()
        glasses.stop()
        val endedAt = JobStore.now()
        // On the single writer, after every write issued before it (notes, events).
        val manifest = withContext(writer) {
          store.appendEvent(id, "job_ended", t = endedAt)
          store.endJob(id, BuildConfig.VERSION_NAME, deviceInfo())
        }
        syncNow()
        val ui = _ui.value
        val waiting = store.pendingCount.value
        speaker.say("Job saved. ${ui.accepted} photos, ${ui.notes} notes." + if (waiting > 0) " $waiting waiting to upload." else "")
        log("job ended: ${manifest.captureIds.size} captures in manifest")
        _ui.update { JobUi(lastAction = "Job saved (${manifest.captureIds.size} items)", lastHeard = it.lastHeard, log = it.log) }
      } finally {
        ending = false
      }
    }
  }

  private fun status() {
    val ui = _ui.value
    val waiting = store.pendingCount.value
    val link = glasses.status.value.phase.name.lowercase()
    speaker.say(if (ui.jobId == null) "No job. Glasses $link." else
      "${ui.accepted} photos, ${ui.notes} notes. ${if (waiting == 0) "All uploaded" else "$waiting waiting for signal"}. Glasses $link.")
  }

  private fun captureImage(type: String, t: Transcript, slots: Map<String, String?>, conf: Map<String, Float>) {
    val jobId = ensureJob() ?: return
    if (capture.isBusy) return speaker.say("Still saving. One moment.")
    val info = CommandInfo(t.text, t.source, t.confidence, slots, conf)
    captureJob = scope.launch {
      val seq = withContext(writer) { store.nextSeq(jobId) }
      when (val out = capture.capture(CaptureCoordinator.Request(jobId, seq, type, info))) {
        is CaptureCoordinator.Outcome.Accepted -> {
          speaker.success()
          val what = if (type == "nameplate") "Nameplate" else
            listOfNotNull("Damage", slots["room"], slots["surface"]).joinToString(", ")
          speaker.say(if (out.flagged.isEmpty()) "$what saved." else "$what saved, flagged for review.")
          if (type == "damage" && slots["room"] != null) _ui.update { it.copy(lastRoom = slots["room"]) }
          refreshCounts(jobId)
          _ui.update { it.copy(lastAction = "$what saved" + if (out.flagged.isNotEmpty()) " (flagged: ${out.flagged.joinToString()})" else "") }
          syncNow()
        }
        is CaptureCoordinator.Outcome.NotTaken -> {
          event(jobId, "capture_not_taken", "$type: ${out.reason}")
          refreshCounts(jobId)
          _ui.update { it.copy(lastAction = "$type not taken: ${out.reason}") }
        }
      }
    }
  }

  private fun saveNote(text: String, t: Transcript) {
    val jobId = ensureJob() ?: return
    val room = _ui.value.lastRoom
    val at = JobStore.now()
    scope.launch {
      withContext(writer) {
        val meta = CaptureMeta(
            jobId = jobId, captureId = store.newId("cap"), seq = store.nextSeq(jobId), type = "note", status = "accepted",
            capturedAt = at, command = CommandInfo(t.text, t.source, t.confidence),
            noteText = text, context = ContextInfo(room), appVersion = BuildConfig.VERSION_NAME,
        )
        store.saveCapture(meta, null)   // notes never need the glasses: they work while disconnected
      }
      speaker.success()
      speaker.say("Noted.")
      refreshCounts(jobId)
      _ui.update { it.copy(lastAction = "Note: $text") }
      syncNow()
    }
  }

  private fun onLinkEvent(e: LinkEvent) {
    val id = _ui.value.jobId ?: return
    event(id, e.type, e.detail)
    log("link: ${e.type} ${e.detail}")
    when (e.type) {
      "disconnected" -> speaker.say("Glasses disconnected. Reconnecting. Voice notes still save.", interrupt = true)
      "reconnected" -> speaker.say("Glasses reconnected.")
      "paused" -> if (_ui.value.phase != JobPhase.PAUSED) speaker.say(
          if (e.detail.startsWith("stream")) "Camera paused. Tap the glasses." else "Glasses paused. Say resume job.")
      "permission_missing" -> speaker.say("Glasses camera permission needed. Check the phone.")
    }
  }

  private fun refreshCounts(jobId: String) {
    scope.launch {
      val metas = withContext(writer) { store.captureMetas(jobId) }
      _ui.update {
        it.copy(accepted = metas.count { m -> m.status == "accepted" && m.type != "note" },
            rejected = metas.count { m -> m.status == "rejected" }, notes = metas.count { m -> m.type == "note" })
      }
    }
  }

  private fun io(block: () -> Unit) {
    scope.launch(writer) { runCatching(block).onFailure { Log.e(TAG, "store write failed", it) } }
  }

  /** Session event, timestamped now (when it happened), written in order on the writer. */
  private fun event(jobId: String, type: String, detail: String = "") {
    val t = JobStore.now()
    io { store.appendEvent(jobId, type, detail, t) }
  }

  private inline fun guard(what: String, block: () -> Unit) {
    try {
      block()
    } catch (e: Exception) {
      Log.e(TAG, "error handling $what", e)
    }
  }

  private fun log(s: String) {
    Log.i(TAG, s)
    _ui.update { it.copy(log = (listOf(s) + it.log).take(40)) }
  }

  private fun deviceInfo() = mapOf(
      "glasses" to glassesLabel(), "phone" to "${Build.MANUFACTURER} ${Build.MODEL}",
      "android" to Build.VERSION.RELEASE, "dat_sdk" to "1.1.0",
  )

  companion object { private const val TAG = "FcJob" }
}
