package com.fieldcapture.voice

import kotlinx.serialization.json.Json
import kotlinx.serialization.json.JsonObject
import kotlinx.serialization.json.jsonArray
import kotlinx.serialization.json.jsonObject
import kotlinx.serialization.json.jsonPrimitive

/** Rooms / surfaces and their spoken aliases, from shared/config/vocabulary.json. */
class Vocabulary(
    val rooms: Map<String, List<String>>,
    val surfaces: Map<String, List<String>>,
    val surfaceCategory: Map<String, String>,
) {
  data class Match(val canonical: String, val confidence: Float, val start: Int, val end: Int)

  /** Longest alias found in [words] (exact first, then fuzzy for words >= 5 letters). */
  fun findRoom(words: List<String>): Match? = find(words, rooms)

  fun findSurface(words: List<String>): Match? = find(words, surfaces)

  private fun find(words: List<String>, table: Map<String, List<String>>): Match? {
    var best: Match? = null
    for ((canonical, aliases) in table) {
      for (alias in aliases + canonical) {
        val aw = alias.split(' ')
        for (i in 0..words.size - aw.size) {
          val window = words.subList(i, i + aw.size)
          val exact = window == aw
          val fuzzy = !exact && aw.all { it.length >= 5 } &&
              window.zip(aw).all { (a, b) -> editDistance(a, b) <= if (b.length >= 7) 2 else 1 }
          if (exact || fuzzy) {
            val conf = if (exact) 0.95f else 0.7f
            val cand = Match(canonical, conf, i, i + aw.size)
            // prefer longer matches ("master bathroom" over "bathroom"), then exact over fuzzy
            if (best == null || aw.size > best.end - best.start ||
                (aw.size == best.end - best.start && conf > best.confidence)) {
              best = cand
            }
          }
        }
      }
    }
    return best
  }

  companion object {
    fun parse(text: String): Vocabulary {
      val root = Json.parseToJsonElement(text).jsonObject
      fun table(key: String): Map<String, List<String>> =
          (root[key] as JsonObject).mapValues { (_, v) -> v.jsonArray.map { it.jsonPrimitive.content } }
      val cat = (root["surface_category"] as JsonObject).mapValues { it.value.jsonPrimitive.content }
      return Vocabulary(table("rooms"), table("surfaces"), cat)
    }

    fun editDistance(a: String, b: String): Int {
      val dp = IntArray(b.length + 1) { it }
      for (i in 1..a.length) {
        var prev = dp[0]
        dp[0] = i
        for (j in 1..b.length) {
          val tmp = dp[j]
          dp[j] = minOf(dp[j] + 1, dp[j - 1] + 1, prev + if (a[i - 1] == b[j - 1]) 0 else 1)
          prev = tmp
        }
      }
      return dp[b.length]
    }
  }
}
