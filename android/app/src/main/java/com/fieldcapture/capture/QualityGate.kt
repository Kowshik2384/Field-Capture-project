package com.fieldcapture.capture

import kotlinx.serialization.SerialName
import kotlinx.serialization.Serializable
import kotlinx.serialization.json.Json

/** Thresholds from shared/config/quality_thresholds.json (same file the eval tunes and reads). */
@Serializable
data class QualityThresholds(
    val version: String,
    val provisional: Boolean = true,
    @SerialName("downscale_long_side") val downscaleLongSide: Int = 480,
    @SerialName("dark_mean_luma_min") val darkMeanLumaMin: Double,
    @SerialName("blur_tile_p90_min") val blurTileP90Min: Double,
    @SerialName("featureless_contrast_min") val featurelessContrastMin: Double = 0.0,
    @SerialName("glare_bright_frac_max") val glareBrightFracMax: Double,
    @SerialName("nameplate_min_text_chars") val nameplateMinTextChars: Int,
    @SerialName("nameplate_min_text_area_frac") val nameplateMinTextAreaFrac: Double,
    @SerialName("nameplate_edge_margin_frac") val nameplateEdgeMarginFrac: Double,
    @SerialName("max_retakes") val maxRetakes: Int = 2,
) {
  companion object {
    private val json = Json { ignoreUnknownKeys = true }
    fun parse(text: String): QualityThresholds = json.decodeFromString(serializer(), text)
  }
}

data class OcrBlock(val text: String, val left: Int, val top: Int, val right: Int, val bottom: Int)

/** Framing signals from on-device OCR; same definition as quality.OcrSummary in Python. */
data class OcrSummary(val nChars: Int, val textAreaFrac: Double, val touchesEdge: Boolean) {
  companion object {
    fun from(blocks: List<OcrBlock>, width: Int, height: Int, edgeMarginFrac: Double): OcrSummary {
      if (blocks.isEmpty() || width <= 0 || height <= 0) return OcrSummary(0, 0.0, false)
      val nChars = blocks.sumOf { b -> b.text.count { it.isLetterOrDigit() } }
      val l = blocks.minOf { it.left }
      val t = blocks.minOf { it.top }
      val r = blocks.maxOf { it.right }
      val btm = blocks.maxOf { it.bottom }
      val area = maxOf(0, r - l).toDouble() * maxOf(0, btm - t) / (width.toDouble() * height)
      val mx = edgeMarginFrac * width
      val my = edgeMarginFrac * height
      val touches = l <= mx || t <= my || r >= width - mx || btm >= height - my
      return OcrSummary(nChars, area, touches)
    }
  }
}

data class Verdict(val passed: Boolean, val reasons: List<String>) {
  /** One short, actionable instruction - the first problem only. */
  val prompt: String? get() = reasons.firstOrNull()?.let { QualityGate.PROMPTS[it] }
}

class QualityGate(val thresholds: QualityThresholds) {
  fun judge(m: QualityMetrics, captureType: String, ocr: OcrSummary?): Verdict {
    val reasons = mutableSetOf<String>()
    val t = thresholds
    if (m.meanLuma < t.darkMeanLumaMin) reasons += "dark"
    if (m.contrastStd < t.featurelessContrastMin) reasons += "featureless"
    if (m.lapTileP90 < t.blurTileP90Min) reasons += "blur"
    if (m.brightFrac > t.glareBrightFracMax) reasons += "glare"
    if (captureType == "nameplate" && ocr != null) {
      if (ocr.nChars < t.nameplateMinTextChars) {
        reasons += "no_text"
      } else {
        if (ocr.touchesEdge) reasons += "cut_off"
        if (ocr.textAreaFrac < t.nameplateMinTextAreaFrac) reasons += "too_far"
      }
    }
    val ordered = PRIORITY.filter { it in reasons }
    return Verdict(ordered.isEmpty(), ordered)
  }

  companion object {
    // "featureless" before "blur": a blank view has no edges either, and "hold still" would be wrong
    val PRIORITY = listOf("dark", "featureless", "blur", "no_text", "cut_off", "too_far", "glare")
    val PROMPTS = mapOf(
        "dark" to "Too dark. Turn on your light.",
        "featureless" to "Nothing in view. Step back and aim at it.",
        "blur" to "Blurry. Hold still.",
        "no_text" to "Can't see the label. Point at the nameplate.",
        "cut_off" to "Label is cut off. Step back a little.",
        "too_far" to "Label too small. Move closer.",
        "glare" to "Glare on the label. Tilt your head a little.",
    )
  }
}
