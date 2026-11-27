package com.fieldcapture.diag

import android.content.Context
import android.content.Intent
import android.os.Build
import android.util.Log
import com.fieldcapture.BuildConfig
import com.fieldcapture.settings.AppSettings
import java.io.File
import java.io.IOException
import java.io.PrintWriter
import java.io.StringWriter
import java.text.SimpleDateFormat
import java.util.Date
import java.util.Locale
import java.util.concurrent.TimeUnit
import okhttp3.MediaType.Companion.toMediaType
import okhttp3.OkHttpClient
import okhttp3.Request
import okhttp3.RequestBody.Companion.toRequestBody

/**
 * Debugging without a laptop or USB cable:
 *  - an uncaught crash is saved to a file, and the next launch shows it (MainActivity's crash screen);
 *  - the app reads its own logcat (an app may read its own log lines without any permission) and
 *    either POSTs it to the back office (saved under backend/data/diagnostics/) or shares it.
 */
object Diagnostics {
  private const val TAG = "FcDiag"
  private const val CRASH_FILE = "last_crash.txt"
  private const val PREFS = "fieldcapture_diag"
  private const val MAX_LOG_CHARS = 1_500_000
  private const val SHARE_HEAD_CHARS = 30_000
  private const val SHARE_TAIL_CHARS = 70_000

  private val http by lazy {
    OkHttpClient.Builder()
        .connectTimeout(10, TimeUnit.SECONDS)
        .writeTimeout(60, TimeUnit.SECONDS)
        .readTimeout(30, TimeUnit.SECONDS)
        .build()
  }

  /** Call first thing in Application.onCreate. */
  fun install(context: Context) {
    val app = context.applicationContext ?: context
    val previous = Thread.getDefaultUncaughtExceptionHandler()
    Thread.setDefaultUncaughtExceptionHandler { thread, e ->
      saveCrash(app, "thread ${thread.name}", e)
      if (previous != null) {
        previous.uncaughtException(thread, e)
      } else {
        android.os.Process.killProcess(android.os.Process.myPid())
        System.exit(10)
      }
    }
  }

  fun saveCrash(context: Context, where: String, e: Throwable) {
    try {
      val sw = StringWriter()
      e.printStackTrace(PrintWriter(sw))
      File(context.filesDir, CRASH_FILE).writeText("${now()} crash in $where\n$sw")
    } catch (t: Throwable) {
      Log.e(TAG, "could not save the crash", t)
    }
  }

  fun lastCrash(context: Context): String? {
    val f = File(context.filesDir, CRASH_FILE)
    return if (f.isFile) runCatching { f.readText() }.getOrNull() else null
  }

  /** A crash the user hasn't looked at yet (shown once, before the code that crashed runs again). */
  fun hasUnseenCrash(context: Context): Boolean {
    val f = File(context.filesDir, CRASH_FILE)
    if (!f.isFile) return false
    val seen = context.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getLong("crash_seen", 0L)
    return f.lastModified() > seen
  }

  fun markCrashSeen(context: Context) {
    val f = File(context.filesDir, CRASH_FILE)
    context.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit()
        .putLong("crash_seen", if (f.isFile) f.lastModified() else System.currentTimeMillis()).apply()
  }

  /** Device info + last crash + this app's own logcat. Blocking (runs logcat): call off the main thread. */
  fun report(context: Context): String {
    val sb = StringBuilder()
    sb.append("FieldCapture ").append(BuildConfig.VERSION_NAME).append(" (").append(BuildConfig.VERSION_CODE).append(")\n")
    sb.append("device ").append(Build.MANUFACTURER).append(' ').append(Build.MODEL)
        .append(", Android ").append(Build.VERSION.RELEASE).append(" (API ").append(Build.VERSION.SDK_INT).append(")\n")
    sb.append("generated ").append(now()).append("\n\n")
    val crash = lastCrash(context)
    if (crash != null) sb.append("=== last crash ===\n").append(crash).append("\n\n")
    sb.append("=== logcat (this app's own lines) ===\n")
    sb.append(readLogcat())
    return sb.toString()
  }

  private fun readLogcat(): String = try {
    val p = ProcessBuilder("logcat", "-d", "-v", "threadtime", "-t", "8000").redirectErrorStream(true).start()
    val text = p.inputStream.bufferedReader().use { it.readText() }
    p.waitFor(5, TimeUnit.SECONDS)
    if (text.length > MAX_LOG_CHARS) text.takeLast(MAX_LOG_CHARS) else text
  } catch (e: Exception) {
    "logcat not readable: $e"
  }

  /** POST the report to the back office. Blocking. Returns a one-line status for the screen. */
  fun send(context: Context, settings: AppSettings): String {
    val text = report(context)
    val base = settings.backendUrl.trimEnd('/')
    return try {
      val req = Request.Builder().url("$base/v1/diagnostics")
          .post(text.toRequestBody("text/plain; charset=utf-8".toMediaType()))
      if (settings.apiToken.isNotBlank()) req.header("X-FC-Token", settings.apiToken)
      http.newCall(req.build()).execute().use { r ->
        if (r.isSuccessful) "Sent ${text.length / 1024} KB. It is in backend/data/diagnostics on the server."
        else "Back office answered ${r.code}: ${r.body?.string().orEmpty().take(120)}"
      }
    } catch (e: IllegalArgumentException) {
      "Bad back-office URL: ${settings.backendUrl}"
    } catch (e: IOException) {
      "Could not reach the back office (${e.javaClass.simpleName}). Use Share instead."
    }
  }

  /** Share sheet (email, chat, notes, copy). Keeps the head (device + crash) and the newest log lines. */
  fun shareIntent(text: String): Intent {
    val body = if (text.length <= SHARE_HEAD_CHARS + SHARE_TAIL_CHARS) text
    else text.take(SHARE_HEAD_CHARS) + "\n\n... (middle cut) ...\n\n" + text.takeLast(SHARE_TAIL_CHARS)
    val send = Intent(Intent.ACTION_SEND).apply {
      type = "text/plain"
      putExtra(Intent.EXTRA_SUBJECT, "FieldCapture logs")
      putExtra(Intent.EXTRA_TEXT, body)
    }
    return Intent.createChooser(send, "Share FieldCapture logs")
  }

  private fun now(): String = SimpleDateFormat("yyyy-MM-dd HH:mm:ss Z", Locale.US).format(Date())
}
