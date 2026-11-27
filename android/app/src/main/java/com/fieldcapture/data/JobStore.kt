package com.fieldcapture.data

import android.content.Context
import java.io.File
import java.io.FileOutputStream
import java.security.MessageDigest
import java.time.Instant
import java.util.UUID
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow

/**
 * On-device store and upload outbox. Same layout as the backend so captures can be pulled with
 * adb straight into the eval (tools/pull_captures.ps1):
 *
 *   <external files>/jobs/<job>/job.json
 *   <external files>/jobs/<job>/captures/<capture>/{image.jpg, meta.json, uploaded.json}
 *   <external files>/jobs/<job>/manifest.json (+ manifest.uploaded.json)
 *
 * Durability rule: a capture exists once meta.json exists. image.jpg is written and fsync'd first,
 * then meta.json is written to a temp file, fsync'd and renamed. A crash or dead battery at any
 * point leaves either a complete capture or nothing - never a half one - and the tech is only told
 * "saved" after the rename.
 */
class JobStore(context: Context) {
  private val root = File(context.getExternalFilesDir(null) ?: context.filesDir, "jobs").apply { mkdirs() }
  private val lock = Any()

  data class Pending(val jobId: String, val captureId: String?, val isManifest: Boolean)

  private val _pendingCount = MutableStateFlow(0)
  val pendingCount: StateFlow<Int> = _pendingCount.asStateFlow()

  init { refreshPending() }

  fun newId(prefix: String): String = "${prefix}_" + UUID.randomUUID().toString().replace("-", "").take(20)

  fun jobDir(jobId: String) = File(root, jobId)
  fun capDir(jobId: String, captureId: String) = File(jobDir(jobId), "captures/$captureId")

  // ------------------------------------------------------------------ jobs

  fun createJob(techId: String, label: String?): JobState = synchronized(lock) {
    val job = JobState(jobId = newId("job"), startedAt = now(), techId = techId, label = label)
    writeAtomic(File(jobDir(job.jobId), "job.json"), FcJson.encodeToString(JobState.serializer(), job).toByteArray())
    job
  }

  fun loadJob(jobId: String): JobState? =
      File(jobDir(jobId), "job.json").takeIf { it.exists() }?.let { FcJson.decodeFromString(JobState.serializer(), it.readText()) }

  /** The job left open when the app was killed mid walk-through, if any. */
  fun openJob(): JobState? = root.listFiles()?.mapNotNull { loadJob(it.name) }
      ?.filter { it.endedAt == null }?.maxByOrNull { it.startedAt }

  fun updateJob(jobId: String, f: (JobState) -> JobState): JobState = synchronized(lock) {
    val cur = loadJob(jobId) ?: error("no job $jobId")
    val next = f(cur)
    writeAtomic(File(jobDir(jobId), "job.json"), FcJson.encodeToString(JobState.serializer(), next).toByteArray())
    next
  }

  fun appendEvent(jobId: String, type: String, detail: String = "", t: String = now()) {
    updateJob(jobId) { it.copy(events = it.events + SessionEvent(t, type, detail)) }
  }

  fun nextSeq(jobId: String): Int {
    var seq = 0
    updateJob(jobId) { seq = it.nextSeq; it.copy(nextSeq = it.nextSeq + 1) }
    return seq
  }

  fun captureMetas(jobId: String): List<CaptureMeta> =
      File(jobDir(jobId), "captures").listFiles()?.mapNotNull { d ->
        File(d, "meta.json").takeIf { it.exists() }?.let { FcJson.decodeFromString(CaptureMeta.serializer(), it.readText()) }
      }?.sortedWith(compareBy({ it.seq }, { it.attempt })) ?: emptyList()

  fun endJob(jobId: String, appVersion: String, device: Map<String, String>): JobManifest = synchronized(lock) {
    val job = updateJob(jobId) { it.copy(endedAt = it.endedAt ?: now()) }
    val manifest = JobManifest(
        jobId = job.jobId, startedAt = job.startedAt, endedAt = job.endedAt, techId = job.techId,
        label = job.label, appVersion = appVersion, device = device, voiceSource = job.voiceSource,
        captureIds = captureMetas(jobId).map { it.captureId }, sessionEvents = job.events,
    )
    writeAtomic(File(jobDir(jobId), "manifest.json"), FcJson.encodeToString(JobManifest.serializer(), manifest).toByteArray())
    refreshPending()
    manifest
  }

  // ------------------------------------------------------------------ captures

  /** Persist a capture (image first, meta last = commit). Returns the image sha256. */
  fun saveCapture(meta: CaptureMeta, jpeg: ByteArray?) {
    val dir = capDir(meta.jobId, meta.captureId).apply { mkdirs() }
    if (jpeg != null) writeAtomic(File(dir, "image.jpg"), jpeg)
    writeAtomic(File(dir, "meta.json"), FcJson.encodeToString(CaptureMeta.serializer(), meta).toByteArray())
    refreshPending()
  }

  fun imageFile(jobId: String, captureId: String): File? =
      File(capDir(jobId, captureId), "image.jpg").takeIf { it.exists() }

  fun metaText(jobId: String, captureId: String): String = File(capDir(jobId, captureId), "meta.json").readText()

  fun manifestText(jobId: String): String? = File(jobDir(jobId), "manifest.json").takeIf { it.exists() }?.readText()

  fun markUploaded(p: Pending, serverStatus: String) {
    val f = if (p.isManifest) File(jobDir(p.jobId), "manifest.uploaded.json")
    else File(capDir(p.jobId, p.captureId!!), "uploaded.json")
    writeAtomic(f, FcJson.encodeToString(UploadMarker.serializer(), UploadMarker(now(), serverStatus)).toByteArray())
    refreshPending()
  }

  fun isUploaded(jobId: String, captureId: String) = File(capDir(jobId, captureId), "uploaded.json").exists()

  /** Everything not yet acknowledged by the server, oldest first; a job's manifest after its captures. */
  fun pending(): List<Pending> {
    val out = mutableListOf<Pending>()
    val jobs = root.listFiles()?.filter { it.isDirectory }?.sortedBy { it.lastModified() } ?: return out
    for (j in jobs) {
      val caps = File(j, "captures").listFiles()?.filter { File(it, "meta.json").exists() && !File(it, "uploaded.json").exists() }
          ?.sortedBy { it.lastModified() } ?: emptyList()
      caps.forEach { out += Pending(j.name, it.name, false) }
      if (File(j, "manifest.json").exists() && !File(j, "manifest.uploaded.json").exists()) out += Pending(j.name, null, true)
    }
    return out
  }

  fun refreshPending() { _pendingCount.value = pending().count { !it.isManifest } }

  fun recentCaptures(limit: Int = 12): List<Pair<CaptureMeta, Boolean>> {
    val jobs = root.listFiles()?.filter { it.isDirectory }?.sortedByDescending { it.lastModified() }?.take(3) ?: return emptyList()
    return jobs.flatMap { j -> captureMetas(j.name).map { it to isUploaded(j.name, it.captureId) } }
        .sortedByDescending { it.first.capturedAt }.take(limit)
  }

  companion object {
    fun now(): String = Instant.now().toString()

    fun sha256(data: ByteArray): String =
        MessageDigest.getInstance("SHA-256").digest(data).joinToString("") { "%02x".format(it) }

    fun writeAtomic(target: File, data: ByteArray) {
      target.parentFile?.mkdirs()
      val tmp = File(target.parentFile, target.name + ".tmp")
      FileOutputStream(tmp).use { out ->
        out.write(data)
        out.fd.sync()
      }
      if (!tmp.renameTo(target)) {
        target.delete()
        check(tmp.renameTo(target)) { "rename failed for $target" }
      }
    }
  }
}
