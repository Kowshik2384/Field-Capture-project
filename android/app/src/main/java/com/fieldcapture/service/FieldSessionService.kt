package com.fieldcapture.service

import android.app.Notification
import android.app.NotificationChannel
import android.app.NotificationManager
import android.app.Service
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.content.pm.ServiceInfo
import android.os.IBinder
import androidx.core.content.ContextCompat

/**
 * Keeps the process (voice, uploads, an open job) alive while the app is running. Started once
 * from the foreground (MainActivity), for as long as the app listens - starting it from the
 * background is not allowed on Android 12+. All real work lives in AppGraph.
 * Note: DAT pauses the RAW glasses stream when the app is not visible, so the screen must stay on
 * during a walk-through; this service keeps everything else alive.
 */
class FieldSessionService : Service() {
  override fun onBind(intent: Intent?): IBinder? = null

  override fun onStartCommand(intent: Intent?, flags: Int, startId: Int): Int {
    val nm = getSystemService(NotificationManager::class.java)
    nm.createNotificationChannel(NotificationChannel(CHANNEL, "Walk-through", NotificationManager.IMPORTANCE_LOW))
    val n = Notification.Builder(this, CHANNEL)
        .setSmallIcon(android.R.drawable.ic_menu_camera)
        .setContentTitle("FieldCapture is listening")
        .setContentText("Voice commands on. Stops when you leave the app with no job open.")
        .setOngoing(true)
        .build()
    val mic = ContextCompat.checkSelfPermission(this, android.Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED
    val type = ServiceInfo.FOREGROUND_SERVICE_TYPE_CONNECTED_DEVICE or (if (mic) ServiceInfo.FOREGROUND_SERVICE_TYPE_MICROPHONE else 0)
    val ok = runCatching { startForeground(1, n, type) }.isSuccess ||
        runCatching { startForeground(1, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_CONNECTED_DEVICE) }.isSuccess
    if (!ok) stopSelf()   // never crash the app over the notification; the walk-through still works on screen
    // Not sticky: after process death the app restarts through MainActivity (which restores the open job).
    return START_NOT_STICKY
  }

  companion object {
    private const val CHANNEL = "fc_job"
    fun start(ctx: Context) { runCatching { ctx.startForegroundService(Intent(ctx, FieldSessionService::class.java)) } }
    fun stop(ctx: Context) { ctx.stopService(Intent(ctx, FieldSessionService::class.java)) }
  }
}
