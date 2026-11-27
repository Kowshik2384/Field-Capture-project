package com.fieldcapture.capture

import android.graphics.Bitmap
import android.graphics.BitmapFactory
import android.os.SystemClock
import android.util.Log
import com.fieldcapture.BuildConfig
import com.fieldcapture.dat.FrameBuffer
import com.fieldcapture.dat.GlassesLink
import com.fieldcapture.data.CaptureMeta
import com.fieldcapture.data.CommandInfo
import com.fieldcapture.data.DeviceInfo
import com.fieldcapture.data.ImageInfo
import com.fieldcapture.data.JobStore
import com.fieldcapture.data.OcrBlockInfo
import com.fieldcapture.data.OcrInfo
import com.fieldcapture.data.QualityInfo
import com.fieldcapture.feedback.Speaker
import com.fieldcapture.settings.AppSettings
import java.io.ByteArrayOutputStream
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.withContext
import kotlinx.coroutines.withTimeoutOrNull

/**
 * One "capture ..." command, end to end on the phone:
 *   settle -> best frame -> JPEG -> quality metrics (+ OCR for nameplates) -> verdict
 *   fail: save the attempt as `rejected`, say ONE specific fix, retake automatically
 *   after [maxRetakes] fails, or if the tech says "keep it": accept, flagged for review
 *
 * The tech is never blocked: worst case is a flagged frame, not a dead end in a dark attic.
 */
class CaptureCoordinator(
    private val glasses: GlassesLink,
    private val store: JobStore,
    private val speaker: Speaker,
    private val settings: AppSettings,
    private val gate: QualityGate,
    private val ocr: Ocr,
    private val glassesLabel: () -> String,
) {
  private val busy = Mutex()
  @Volatile private var decision: CompletableDeferred<Decision>? = null
  @Volatile private var finishing = false

  enum class Decision { RETAKE, KEEP }

  sealed interface Outcome {
    data class Accepted(val meta: CaptureMeta, val flagged: List<String>) : Outcome
    data class NotTaken(val reason: String) : Outcome
  }

  data class Request(
      val jobId: String,
      val seq: Int,
      val type: String,                 // nameplate | damage
      val command: CommandInfo,
  )

  val isBusy: Boolean get() = busy.isLocked

  /** Routed here by the job controller while we wait after a failed frame. */
  fun decide(d: Decision): Boolean = decision?.complete(d) ?: false

  /** Job is ending: accept the current frame (flagged) at the next step, no more retakes or waits. */
  fun finishNow() {
    if (!busy.isLocked) return
    finishing = true
    decision?.complete(Decision.KEEP)
  }

  suspend fun capture(req: Request): Outcome {
    if (!busy.tryLock()) return Outcome.NotTaken("busy")
    try {
      var retakeOf: String? = null
      val maxRetakes = gate.thresholds.maxRetakes
      for (attempt in 1..(maxRetakes + 1)) {
        if (!glasses.isStreamingFresh()) {
          speaker.problem()
          speaker.say("Glasses not streaming. Capture not taken.", interrupt = true)
          return Outcome.NotTaken("glasses not streaming")
        }
        speaker.shutter()
        delay(SETTLE_MS) // head movement right after speaking is the main blur source
        val t0 = SystemClock.elapsedRealtime()
        val shot = acquire() ?: run {
          speaker.say("No frame from the glasses. Capture not taken.", interrupt = true)
          return Outcome.NotTaken("no frame")
        }
        val (jpeg, w, h, argb) = withContext(Dispatchers.Default) { encodeAndReload(shot.bitmap) }
        val metrics = withContext(Dispatchers.Default) { QualityMetrics.fromArgb(argb, w, h, gate.thresholds.downscaleLongSide) }
        var ocrRes: Ocr.Result? = null
        if (req.type == "nameplate") ocrRes = ocr.read(shot.bitmap)
        val summary = ocrRes?.let {
          OcrSummary.from(scale(it.blocks, shot.bitmap.width, shot.bitmap.height, w, h), w, h, gate.thresholds.nameplateEdgeMarginFrac)
        }
        val verdict = gate.judge(metrics, req.type, summary)
        val measureOnly = settings.gateMode == "measure_only"
        val lastAttempt = attempt == maxRetakes + 1 || finishing
        val captureMs = SystemClock.elapsedRealtime() - t0

        if (verdict.passed || measureOnly || lastAttempt) {
          val flagged = if (verdict.passed || measureOnly) emptyList() else verdict.reasons
          val meta = buildMeta(req, store.newId("cap"), "accepted", attempt, retakeOf, jpeg, w, h, metrics, verdict, flagged, ocrRes, shot, captureMs)
          withContext(Dispatchers.IO) { store.saveCapture(meta, jpeg) }
          return Outcome.Accepted(meta, flagged)
        }

        // failed: keep the frame as evidence (and as real eval data), then ask for one fix
        val rejectedId = store.newId("cap")
        val rejected = buildMeta(req, rejectedId, "rejected", attempt, retakeOf, jpeg, w, h, metrics, verdict, emptyList(), ocrRes, shot, captureMs)
        withContext(Dispatchers.IO) { store.saveCapture(rejected, jpeg) }
        retakeOf = rejectedId
        if (!finishing) {
          speaker.problem()
          speaker.say("${verdict.prompt} Retaking.", interrupt = true)
        }
        val d = CompletableDeferred<Decision>()
        decision = d
        if (finishing) d.complete(Decision.KEEP)   // job is ending: don't wait for an answer
        // wait for the prompt to finish, then a beat to fix it; "keep it" accepts as-is
        val choice = withTimeoutOrNull(RETAKE_WINDOW_MS) {
          while (speaker.isSpeaking()) delay(100)
          withTimeoutOrNull(FIX_TIME_MS) { d.await() } ?: Decision.RETAKE
        } ?: Decision.RETAKE
        decision = null
        if (choice == Decision.KEEP) {
          val meta = buildMeta(req, store.newId("cap"), "accepted", attempt, rejectedId, jpeg, w, h, metrics, verdict, verdict.reasons, ocrRes, shot, captureMs)
          withContext(Dispatchers.IO) { store.saveCapture(meta, jpeg) }
          return Outcome.Accepted(meta, verdict.reasons)
        }
      }
      return Outcome.NotTaken("unreachable")
    } finally {
      decision = null
      finishing = false
      busy.unlock()
    }
  }

  private data class Shot(val bitmap: Bitmap, val source: String)

  /** auto: in-stream photo on real glasses; best recent stream frame on the mock. */
  private suspend fun acquire(): Shot? {
    val mode = settings.frameSource.let { if (it == "auto") (if (settings.useMock) "stream" else "photo") else it }
    if (mode == "photo") {
      glasses.capturePhoto()?.let { return Shot(withContext(Dispatchers.Default) { limit(it) }, "photo") }
      Log.w(TAG, "photo failed; falling back to stream frame")
    }
    return withContext(Dispatchers.Default) {
      val best = glasses.frames.sharpest(BEST_FRAME_WINDOW_MS) ?: return@withContext null
      FrameBuffer.toBitmap(best.first, glasses.frames.layout, settings.swapUv)?.let { Shot(it, "stream_frame") }
    }
  }

  /** Full-resolution photos (up to 4032x3024) would cost ~150 MB in intermediate arrays: cap them. */
  private fun limit(bmp: Bitmap): Bitmap {
    val long = maxOf(bmp.width, bmp.height)
    if (long <= MAX_PROCESS_SIDE) return bmp
    val k = MAX_PROCESS_SIDE.toFloat() / long
    return Bitmap.createScaledBitmap(bmp, (bmp.width * k).toInt(), (bmp.height * k).toInt(), true)
  }

  private data class Encoded(val jpeg: ByteArray, val w: Int, val h: Int, val argb: IntArray)

  /** Metrics are computed on the decoded JPEG - the same pixels the backend and the eval will see. */
  private fun encodeAndReload(bmp: Bitmap): Encoded {
    val out = ByteArrayOutputStream()
    bmp.compress(Bitmap.CompressFormat.JPEG, JPEG_QUALITY, out)
    val jpeg = out.toByteArray()
    val dec = BitmapFactory.decodeByteArray(jpeg, 0, jpeg.size) ?: error("JPEG re-decode failed")
    val px = IntArray(dec.width * dec.height)
    dec.getPixels(px, 0, dec.width, 0, 0, dec.width, dec.height)
    return Encoded(jpeg, dec.width, dec.height, px)
  }

  private fun scale(blocks: List<OcrBlock>, fromW: Int, fromH: Int, toW: Int, toH: Int): List<OcrBlock> {
    if (fromW == toW && fromH == toH) return blocks
    val sx = toW.toDouble() / fromW
    val sy = toH.toDouble() / fromH
    return blocks.map { OcrBlock(it.text, (it.left * sx).toInt(), (it.top * sy).toInt(), (it.right * sx).toInt(), (it.bottom * sy).toInt()) }
  }

  private fun buildMeta(
      req: Request, id: String, status: String, attempt: Int, retakeOf: String?, jpeg: ByteArray, w: Int, h: Int,
      m: QualityMetrics, v: Verdict, flagged: List<String>, ocrRes: Ocr.Result?, shot: Shot, captureMs: Long,
  ) = CaptureMeta(
      jobId = req.jobId, captureId = id, seq = req.seq, type = req.type, status = status,
      attempt = attempt, retakeOf = retakeOf, capturedAt = JobStore.now(), command = req.command,
      device = DeviceInfo(shot.source, glassesLabel(), glasses.status.value.phase.name, glasses.frames.fps(), glasses.frames.layout),
      image = ImageInfo(w, h, JobStore.sha256(jpeg), jpeg.size),
      quality = QualityInfo(if (v.passed) "pass" else "fail", v.reasons, flagged, m.toMap(),
          gate.thresholds.version, settings.gateMode, captureMs),
      ocr = ocrRes?.let { r -> OcrInfo(r.text, scale(r.blocks, shot.bitmap.width, shot.bitmap.height, w, h).map { OcrBlockInfo(it.text, listOf(it.left, it.top, it.right, it.bottom)) }, r.ms) },
      appVersion = BuildConfig.VERSION_NAME,
  )

  companion object {
    private const val TAG = "FcCapture"
    // pick the sharpest frame from 100-700 ms after the shutter tone: late enough that the head
    // has stopped moving after speaking, early enough that the tech hasn't turned away yet
    const val SETTLE_MS = 700L
    const val BEST_FRAME_WINDOW_MS = 600L
    const val FIX_TIME_MS = 2_500L
    const val RETAKE_WINDOW_MS = 9_000L
    const val JPEG_QUALITY = 90
    const val MAX_PROCESS_SIDE = 2048
  }
}
