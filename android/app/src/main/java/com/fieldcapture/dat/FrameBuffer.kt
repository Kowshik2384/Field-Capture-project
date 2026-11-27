package com.fieldcapture.dat

import android.graphics.Bitmap
import android.os.SystemClock
import com.fieldcapture.capture.QualityMetrics
import java.nio.ByteBuffer
import kotlin.math.abs
import kotlin.math.max
import kotlin.math.min

/**
 * Ring buffer of the last ~1 s of raw (decoded YUV) stream frames, using pre-allocated arrays so
 * 15 fps of 720p does not churn the GC.
 *
 * DAT docs say only that VideoFrame.buffer "holds YUV pixel data" - the layout is not documented.
 * Every 4:2:0 layout (I420, NV12, NV21) starts with the full-resolution Y plane, so sharpness and
 * brightness work regardless. For colour we detect planar vs semi-planar from the data
 * (interleaved U/V alternates byte to byte), and expose a U/V swap toggle in the debug panel.
 */
class FrameBuffer(private val capacity: Int = 16) {
  class Slot {
    var data = ByteArray(0)
    var size = 0
    var width = 0
    var height = 0
    var tMs = 0L
  }

  private val slots = Array(capacity) { Slot() }
  private var head = 0
  private var count = 0
  private val lock = Any()
  @Volatile
  var layout: String = "unknown"
    private set
  private val fpsWindow = ArrayDeque<Long>()

  fun clear() = synchronized(lock) { count = 0; fpsWindow.clear() }

  fun push(buf: ByteBuffer, width: Int, height: Int) {
    val n = buf.remaining()
    synchronized(lock) {
      val s = slots[head]
      if (s.data.size < n) s.data = ByteArray(n)
      buf.duplicate().get(s.data, 0, n)
      s.size = n; s.width = width; s.height = height; s.tMs = SystemClock.elapsedRealtime()
      head = (head + 1) % capacity
      count = min(count + 1, capacity)
      fpsWindow.addLast(s.tMs)
      while (fpsWindow.isNotEmpty() && s.tMs - fpsWindow.first() > 2_000) fpsWindow.removeFirst()
      if (layout == "unknown" && n >= width * height * 3 / 2) layout = detectLayout(s)
    }
  }

  fun lastFrameAgeMs(): Long? = synchronized(lock) {
    if (count == 0) null else SystemClock.elapsedRealtime() - slots[(head - 1 + capacity) % capacity].tMs
  }

  fun fps(): Float = synchronized(lock) { if (fpsWindow.size < 2) 0f else (fpsWindow.size - 1) * 1000f / max(1, (fpsWindow.last() - fpsWindow.first()).toInt()) }

  /** Copy of frames newer than [windowMs], newest first. */
  fun recent(windowMs: Long): List<Slot> = synchronized(lock) {
    val now = SystemClock.elapsedRealtime()
    (0 until count).map { slots[(head - 1 - it + capacity * 2) % capacity] }
        .filter { now - it.tMs <= windowMs }
        .map { src -> Slot().also { it.data = src.data.copyOf(src.size); it.size = src.size; it.width = src.width; it.height = src.height; it.tMs = src.tMs } }
  }

  /** Copy of the newest frame only (cheap enough for the preview). */
  fun latest(): Slot? = synchronized(lock) {
    if (count == 0) return@synchronized null
    val src = slots[(head - 1 + capacity) % capacity]
    Slot().also { it.data = src.data.copyOf(src.size); it.size = src.size; it.width = src.width; it.height = src.height; it.tMs = src.tMs }
  }

  /** Sharpest recent frame (tile-p90 Laplacian on a small Y plane): a hands-free "hold still" assist. */
  fun sharpest(windowMs: Long): Pair<Slot, Double>? =
      recent(windowMs).map { it to sharpness(it) }.maxByOrNull { it.second }

  companion object {
    fun yPlane(s: Slot): IntArray {
      val n = s.width * s.height
      val out = IntArray(n)
      for (i in 0 until min(n, s.size)) out[i] = s.data[i].toInt() and 0xff
      return out
    }

    fun sharpness(s: Slot): Double =
        if (s.width < 8 || s.height < 8) 0.0 else QualityMetrics.fromLuma(yPlane(s), s.width, s.height, 240).lapTileP90

    private fun detectLayout(s: Slot): String {
      val ySize = s.width * s.height
      val chroma = (s.size - ySize).coerceAtMost(ySize / 2)
      if (chroma < 64) return "y_only"
      var adj = 0L
      var stride2 = 0L
      val step = max(1, chroma / 4000)
      var i = ySize
      while (i + 2 < ySize + chroma) {
        val a = s.data[i].toInt() and 0xff
        adj += abs(a - (s.data[i + 1].toInt() and 0xff))
        stride2 += abs(a - (s.data[i + 2].toInt() and 0xff))
        i += step * 2
      }
      // semi-planar: neighbours are U vs V (differ), stride-2 are same channel (similar)
      return if (adj > stride2 * 1.3) "nv12" else "i420"
    }

    /** BT.601 limited-range YUV 4:2:0 -> ARGB bitmap. Null if the buffer is smaller than a Y plane. */
    fun toBitmap(s: Slot, layout: String, swapUv: Boolean): Bitmap? {
      val w = s.width
      val h = s.height
      val ySize = w * h
      if (w <= 0 || h <= 0 || s.size < ySize) return null
      val px = IntArray(ySize)
      val d = s.data
      val cw = (w + 1) / 2
      val ch = (h + 1) / 2
      val qSize = cw * ch
      val hasChroma = s.size >= ySize + 2 * qSize && layout != "y_only"
      for (y in 0 until h) {
        for (x in 0 until w) {
          val yy = ((d[y * w + x].toInt() and 0xff) - 16).coerceAtLeast(0)
          var u = 128
          var v = 128
          if (hasChroma) {
            val ci = (y / 2) * cw + (x / 2)
            if (layout == "i420") {
              u = d[ySize + ci].toInt() and 0xff
              v = d[ySize + qSize + ci].toInt() and 0xff
            } else {
              u = d[ySize + ci * 2].toInt() and 0xff
              v = d[ySize + ci * 2 + 1].toInt() and 0xff
            }
            if (swapUv) { val t = u; u = v; v = t }
          }
          val c = 1192 * yy
          val du = u - 128
          val dv = v - 128
          val r = ((c + 1634 * dv) shr 10).coerceIn(0, 255)
          val g = ((c - 833 * dv - 400 * du) shr 10).coerceIn(0, 255)
          val b = ((c + 2066 * du) shr 10).coerceIn(0, 255)
          px[y * w + x] = (0xff shl 24) or (r shl 16) or (g shl 8) or b
        }
      }
      return Bitmap.createBitmap(px, w, h, Bitmap.Config.ARGB_8888)
    }

    /** Small grayscale preview from the Y plane, cheap enough for a few fps on the UI. */
    fun preview(s: Slot, factor: Int = 4): Bitmap? {
      val w = s.width / factor
      val h = s.height / factor
      if (w <= 0 || h <= 0 || s.size < s.width * s.height) return null
      val px = IntArray(w * h)
      for (y in 0 until h) for (x in 0 until w) {
        val v = s.data[(y * factor) * s.width + x * factor].toInt() and 0xff
        px[y * w + x] = (0xff shl 24) or (v shl 16) or (v shl 8) or v
      }
      return Bitmap.createBitmap(px, w, h, Bitmap.Config.ARGB_8888)
    }
  }
}
