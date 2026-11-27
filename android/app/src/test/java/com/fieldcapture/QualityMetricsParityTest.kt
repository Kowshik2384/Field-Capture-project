package com.fieldcapture

import com.fieldcapture.capture.QualityMetrics
import java.io.File
import javax.imageio.ImageIO
import kotlinx.serialization.json.Json
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive
import org.junit.Assert.assertEquals
import org.junit.Test

/**
 * The phone and the eval must compute the same quality numbers, otherwise thresholds tuned in
 * Python don't mean what we think on the device. Golden files: python tools/make_golden.py
 */
class QualityMetricsParityTest {
  private val dir = File("../../shared/golden")

  @Test fun matchesPythonReference() {
    val expected = Json.parseToJsonElement(File(dir, "expected_metrics.json").readText()).jsonObject
    for ((name, exp) in expected) {
      val img = ImageIO.read(File(dir, "$name.png"))
      val w = img.width
      val h = img.height
      val argb = img.getRGB(0, 0, w, h, null, 0, w)
      val got = QualityMetrics.fromArgb(argb, w, h, 480).toMap()
      for ((k, v) in exp.jsonObject) {
        val e = v.jsonPrimitive.content.toDouble()
        assertEquals("$name.$k", e, got.getValue(k), 1e-3 + 1e-6 * kotlin.math.abs(e))
      }
    }
  }
}
