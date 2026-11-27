package com.fieldcapture.sync

import android.content.Context
import android.net.ConnectivityManager
import android.net.Network
import android.net.NetworkCapabilities
import android.net.NetworkRequest
import android.util.Log
import androidx.work.BackoffPolicy
import androidx.work.Constraints
import androidx.work.CoroutineWorker
import androidx.work.ExistingWorkPolicy
import androidx.work.NetworkType
import androidx.work.OneTimeWorkRequestBuilder
import androidx.work.WorkManager
import androidx.work.WorkerParameters
import com.fieldcapture.FieldCaptureApp
import com.fieldcapture.data.JobStore
import com.fieldcapture.settings.AppSettings
import java.io.IOException
import java.time.Instant
import java.util.concurrent.TimeUnit
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.flow.MutableStateFlow
import kotlinx.coroutines.flow.StateFlow
import kotlinx.coroutines.flow.asStateFlow
import kotlinx.coroutines.launch
import kotlinx.coroutines.sync.Mutex
import kotlinx.coroutines.sync.withLock
import kotlinx.coroutines.withContext
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.MultipartBody
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.asRequestBody
import okhttp3.RequestBody.Companion.toRequestBody

data class SyncStatus(
    val lastSuccessAt: String? = null,
    val lastError: String? = null,      // transient: cleared by the next successful drain
    val parked: Int = 0,                // items the server refused for good (kept on the phone)
    val running: Boolean = false,
)

/**
 * Drains the outbox. Every request is an idempotent PUT keyed by the client-generated id, so a
 * retry after a lost response (very common on bad signal) is answered "duplicate" and nothing is
 * stored twice. Order: captures oldest first, a job's manifest last. Drains are serialised and
 * loop until nothing is pending, so captures saved during an upload go out in the same run.
 *
 * Response handling (matches backend/app/main.py):
 *   2xx with a JSON body     -> uploaded
 *   2xx without JSON         -> retry later (captive Wi-Fi login page or wrong URL, not our server)
 *   400 / 413 / 422         -> parked: the server will never accept it as-is. Files stay on the
 *                               phone, the error stays visible, the queue keeps moving.
 *   401 / 403 / 404 / 409 /
 *   408 / 429 / 5xx / IO     -> retry later (bad token/URL is a config problem, 409 = truncated upload;
 *                               an item that gets 409 five times is parked instead)
 */
class Uploader(private val store: JobStore, private val settings: AppSettings) {
  private val http = OkHttpClient.Builder()
      .connectTimeout(10, TimeUnit.SECONDS)
      .writeTimeout(60, TimeUnit.SECONDS)
      .readTimeout(30, TimeUnit.SECONDS)
      .build()
  private val mutex = Mutex()
  /** 409s per item (only touched inside the drain mutex). A hash that never matches isn't transient. */
  private val conflicts = HashMap<String, Int>()

  private val _status = MutableStateFlow(SyncStatus())
  val status: StateFlow<SyncStatus> = _status.asStateFlow()

  enum class Outcome { DONE, RETRY }

  suspend fun drain(): Outcome = mutex.withLock {
    withContext(Dispatchers.IO) {
      _status.value = _status.value.copy(running = true)
      try {
        var rounds = 0
        while (rounds++ < 50) {
          val batch = store.pending()
          if (batch.isEmpty()) break
          for (p in batch) {
            if (uploadOne(p) == Outcome.RETRY) return@withContext Outcome.RETRY
          }
        }
        _status.value = _status.value.copy(lastSuccessAt = Instant.now().toString(), lastError = null)
        Outcome.DONE
      } finally {
        _status.value = _status.value.copy(running = false)
        store.refreshPending()
      }
    }
  }

  private fun bumpConflict(p: JobStore.Pending): Int {
    val key = p.toString()
    val n = (conflicts[key] ?: 0) + 1
    conflicts[key] = n
    return n
  }

  private fun uploadOne(p: JobStore.Pending): Outcome {
    val base = settings.backendUrl.trimEnd('/')
    val req = try {
      if (p.isManifest) {
        val body = (store.manifestText(p.jobId) ?: return Outcome.DONE).toRequestBody(JSON)
        Request.Builder().url("$base/v1/jobs/${p.jobId}/manifest").put(body)
      } else {
        val cid = p.captureId!!
        val mb = MultipartBody.Builder().setType(MultipartBody.FORM)
            .addFormDataPart("meta", store.metaText(p.jobId, cid))
        store.imageFile(p.jobId, cid)?.let { mb.addFormDataPart("image", "image.jpg", it.asRequestBody(JPEG)) }
        Request.Builder().url("$base/v1/jobs/${p.jobId}/captures/$cid").put(mb.build())
      }
    } catch (e: IllegalArgumentException) {   // malformed backend URL
      _status.value = _status.value.copy(lastError = "bad back-office URL: ${settings.backendUrl}")
      return Outcome.RETRY
    }
    req.header("X-FC-Client-Time", Instant.now().toString())
    if (settings.apiToken.isNotBlank()) req.header("X-FC-Token", settings.apiToken)
    return try {
      http.newCall(req.build()).execute().use { resp ->
        val body = resp.body?.string().orEmpty()
        when {
          // A Wi-Fi login page (hotel, office) or a wrong URL can answer 200 with HTML. The back
          // office always answers JSON, so anything else is NOT an upload: keep the item and retry.
          resp.isSuccessful && resp.header("Content-Type")?.contains("json", ignoreCase = true) != true -> {
            Log.w(TAG, "2xx but not JSON for $p (${resp.header("Content-Type")}): ${body.take(120)}")
            _status.value = _status.value.copy(
                lastError = "reply is not from the back office - Wi-Fi login page or wrong URL?")
            Outcome.RETRY
          }
          resp.isSuccessful -> {
            val st = Regex("\"status\"\\s*:\\s*\"(\\w+)\"").find(body)?.groupValues?.get(1) ?: "ok"
            store.markUploaded(p, st)
            Outcome.DONE
          }
          resp.code == 400 || resp.code == 413 || resp.code == 422 -> {
            Log.e(TAG, "server refused $p: ${resp.code} ${body.take(200)}")
            store.markUploaded(p, "parked_${resp.code}")
            _status.value = _status.value.copy(parked = _status.value.parked + 1)
            Outcome.DONE
          }
          resp.code == 409 && bumpConflict(p) >= MAX_CONFLICTS -> {
            Log.e(TAG, "image hash keeps mismatching for $p - parking it")
            store.markUploaded(p, "parked_409")
            _status.value = _status.value.copy(parked = _status.value.parked + 1)
            Outcome.DONE
          }
          else -> {
            _status.value = _status.value.copy(lastError = when (resp.code) {
              401, 403 -> "back office refused the token (${resp.code}) - check Setup"
              404 -> "back-office URL wrong? (404)"
              else -> "server ${resp.code}"
            })
            Outcome.RETRY
          }
        }
      }
    } catch (e: IOException) {
      _status.value = _status.value.copy(lastError = "offline: ${e.javaClass.simpleName}")
      Outcome.RETRY
    }
  }

  companion object {
    private const val TAG = "FcUploader"
    private const val MAX_CONFLICTS = 5
    private val JSON = "application/json".toMediaType()
    private val JPEG = "image/jpeg".toMediaType()
  }
}

class UploadWorker(ctx: Context, params: WorkerParameters) : CoroutineWorker(ctx, params) {
  override suspend fun doWork(): Result {
    val app = applicationContext as FieldCaptureApp
    if (!app.isReady) return Result.failure()   // the app could not start: nothing to upload with
    val graph = app.graph
    return when (graph.uploader.drain()) {
      Uploader.Outcome.DONE -> Result.success()
      Uploader.Outcome.RETRY -> Result.retry()
    }
  }
}

object SyncScheduler {
  private const val WORK = "fc-upload"

  /**
   * Durable path: WorkManager runs the drain when there is a network and survives app death and
   * reboots. KEEP + a drain that loops until empty means new captures ride along with a running
   * drain; LINEAR 30 s backoff keeps retries frequent after a long dead zone.
   */
  fun kick(context: Context) {
    val req = OneTimeWorkRequestBuilder<UploadWorker>()
        .setConstraints(Constraints.Builder().setRequiredNetworkType(NetworkType.CONNECTED).build())
        .setBackoffCriteria(BackoffPolicy.LINEAR, 30, TimeUnit.SECONDS)
        .build()
    WorkManager.getInstance(context).enqueueUniqueWork(WORK, ExistingWorkPolicy.KEEP, req)
  }

  /** Fast path while the app is alive: drain the moment a usable network appears. */
  fun watchNetwork(context: Context, scope: CoroutineScope, uploader: Uploader) {
    val cm = context.getSystemService(ConnectivityManager::class.java) ?: return
    val req = NetworkRequest.Builder().addCapability(NetworkCapabilities.NET_CAPABILITY_INTERNET).build()
    cm.registerNetworkCallback(req, object : ConnectivityManager.NetworkCallback() {
      override fun onAvailable(network: Network) {
        scope.launch {
          if (uploader.drain() == Uploader.Outcome.RETRY) kick(context)
        }
      }
    })
  }
}
