package com.fieldcapture.capture

import kotlin.math.ceil
import kotlin.math.floor
import kotlin.math.max
import kotlin.math.sqrt

/**
 * Frame quality metrics. A line-for-line port of backend/app/quality.py: integer luma, integer box
 * downscale, integer Laplacian, sums in Long (exact), so phone and eval compute identical numbers.
 * QualityMetricsParityTest checks this against shared/golden/expected_metrics.json.
 *
 * Pure Kotlin (no android.*) so it runs in JVM unit tests.
 */
data class QualityMetrics(
    val width: Int,
    val height: Int,
    val smallWidth: Int,
    val smallHeight: Int,
    val meanLuma: Double,
    val p90Luma: Double,
    val darkFrac: Double,
    val brightFrac: Double,
    val contrastStd: Double,
    val lapVar: Double,
    val lapTileP90: Double,
) {
  fun toMap(): Map<String, Double> = mapOf(
      "width" to width.toDouble(), "height" to height.toDouble(),
      "small_width" to smallWidth.toDouble(), "small_height" to smallHeight.toDouble(),
      "mean_luma" to meanLuma, "p90_luma" to p90Luma, "dark_frac" to darkFrac,
      "bright_frac" to brightFrac, "contrast_std" to contrastStd, "lap_var" to lapVar,
      "lap_tile_p90" to lapTileP90,
  )

  companion object {
    const val DARK_PIXEL = 40
    const val BRIGHT_PIXEL = 250
    const val TILE_GRID = 8

    /** ARGB pixels (Bitmap.getPixels order) -> BT.601 fixed-point luma, same as PIL "L". */
    fun lumaFromArgb(argb: IntArray): IntArray {
      val out = IntArray(argb.size)
      for (i in argb.indices) {
        val p = argb[i]
        val r = ((p shr 16) and 0xff).toLong()
        val g = ((p shr 8) and 0xff).toLong()
        val b = (p and 0xff).toLong()
        out[i] = ((r * 19595 + g * 38470 + b * 7471 + 32768) shr 16).toInt()
      }
      return out
    }

    fun downscaleFactor(h: Int, w: Int, longSide: Int): Int =
        max(1, ceil(max(h, w).toDouble() / longSide).toInt())

    /** Integer box filter; returns (pixels, width, height). */
    fun boxDownscale(y: IntArray, w: Int, h: Int, longSide: Int): Triple<IntArray, Int, Int> {
      val f = downscaleFactor(h, w, longSide)
      if (f == 1) return Triple(y.copyOf(), w, h)
      val sw = w / f
      val sh = h / f
      val out = IntArray(sw * sh)
      val ff = (f * f).toLong()
      for (by in 0 until sh) {
        for (bx in 0 until sw) {
          var s = 0L
          for (dy in 0 until f) {
            val row = (by * f + dy) * w + bx * f
            for (dx in 0 until f) s += y[row + dx]
          }
          out[by * sw + bx] = Math.floorDiv(s, ff).toInt()
        }
      }
      return Triple(out, sw, sh)
    }

    /** Population variance as E[x^2]-E[x]^2 from exact Long sums (matches numpy on ints). */
    private fun variance(sum: Long, sum2: Long, n: Long): Double {
      if (n == 0L) return 0.0
      val nd = n.toDouble()
      val mean = sum.toDouble() / nd
      return max(0.0, sum2.toDouble() / nd - mean * mean)
    }

    fun fromArgb(argb: IntArray, width: Int, height: Int, longSide: Int = 480): QualityMetrics =
        fromLuma(lumaFromArgb(argb), width, height, longSide)

    fun fromLuma(yFull: IntArray, width: Int, height: Int, longSide: Int = 480): QualityMetrics {
      val (y, sw, sh) = boxDownscale(yFull, width, height, longSide)
      val n = y.size.toLong()
      val hist = LongArray(256)
      var sum = 0L
      var sum2 = 0L
      for (v in y) {
        hist[v.coerceIn(0, 255)]++
        sum += v
        sum2 += v.toLong() * v
      }
      val mean = sum.toDouble() / n.toDouble()
      val target = ceil(0.9 * n.toDouble()).toLong()
      var cum = 0L
      var p90 = 255
      for (i in 0 until 256) {
        cum += hist[i]
        if (cum >= target) { p90 = i; break }
      }
      var dark = 0L
      for (i in 0 until DARK_PIXEL) dark += hist[i]
      var bright = 0L
      for (i in BRIGHT_PIXEL + 1 until 256) bright += hist[i]
      val contrast = sqrt(variance(sum, sum2, n))

      // Laplacian over the interior: (sh-2) x (sw-2)
      val lw = sw - 2
      val lh = sh - 2
      val lap = IntArray(max(0, lw) * max(0, lh))
      var ls = 0L
      var ls2 = 0L
      if (lw > 0 && lh > 0) {
        for (yy in 0 until lh) {
          for (xx in 0 until lw) {
            val c = (yy + 1) * sw + (xx + 1)
            val v = y[c - sw] + y[c + sw] + y[c - 1] + y[c + 1] - 4 * y[c]
            lap[yy * lw + xx] = v
            ls += v
            ls2 += v.toLong() * v
          }
        }
      }
      val lapVar = variance(ls, ls2, lap.size.toLong())

      val tiles = ArrayList<Double>(TILE_GRID * TILE_GRID)
      if (lw > 0 && lh > 0) {
        for (ty in 0 until TILE_GRID) {
          val y0 = (ty * lh) / TILE_GRID
          val y1 = ((ty + 1) * lh) / TILE_GRID
          for (tx in 0 until TILE_GRID) {
            val x0 = (tx * lw) / TILE_GRID
            val x1 = ((tx + 1) * lw) / TILE_GRID
            var s = 0L
            var s2 = 0L
            var cnt = 0L
            for (yy in y0 until y1) {
              for (xx in x0 until x1) {
                val v = lap[yy * lw + xx].toLong()
                s += v
                s2 += v * v
                cnt++
              }
            }
            if (cnt > 0) tiles.add(variance(s, s2, cnt))
          }
        }
      }
      tiles.sort()
      val tileP90 = if (tiles.isEmpty()) 0.0 else tiles[floor(0.9 * (tiles.size - 1)).toInt()]

      return QualityMetrics(
          width = width, height = height, smallWidth = sw, smallHeight = sh,
          meanLuma = mean, p90Luma = p90.toDouble(),
          darkFrac = dark.toDouble() / n.toDouble(), brightFrac = bright.toDouble() / n.toDouble(),
          contrastStd = contrast, lapVar = lapVar, lapTileP90 = tileP90,
      )
    }
  }
}
