package com.fieldcapture.capture

import android.graphics.Bitmap
import com.google.mlkit.vision.common.InputImage
import com.google.mlkit.vision.text.TextRecognition
import com.google.mlkit.vision.text.latin.TextRecognizerOptions
import kotlin.coroutines.resume
import kotlinx.coroutines.suspendCancellableCoroutine

/**
 * On-device OCR (ML Kit, bundled model, works offline). Two jobs:
 *  1. framing check for nameplates before the tech walks away (no text / cut off / too far)
 *  2. an independent second reader the backend compares the vision model's answer against
 */
class Ocr {
  private val recognizer = TextRecognition.getClient(TextRecognizerOptions.DEFAULT_OPTIONS)

  data class Result(val text: String, val blocks: List<OcrBlock>, val ms: Long)

  suspend fun read(bitmap: Bitmap): Result {
    val t0 = System.currentTimeMillis()
    return suspendCancellableCoroutine { cont ->
      recognizer.process(InputImage.fromBitmap(bitmap, 0))
          .addOnSuccessListener { text ->
            val blocks = text.textBlocks.mapNotNull { b ->
              val r = b.boundingBox ?: return@mapNotNull null
              OcrBlock(b.text, r.left, r.top, r.right, r.bottom)
            }
            cont.resume(Result(text.text, blocks, System.currentTimeMillis() - t0))
          }
          .addOnFailureListener { cont.resume(Result("", emptyList(), System.currentTimeMillis() - t0)) }
    }
  }
}
