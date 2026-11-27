package com.fieldcapture.voice

/** Everything the tech can say. Adding a command = a new subclass + a CommandSpec below. */
sealed interface Command {
  data object StartJob : Command
  data object PauseJob : Command
  data object ResumeJob : Command
  data object EndJob : Command
  data object Retake : Command
  data object Keep : Command
  data object Status : Command
  data object CaptureNameplate : Command
  data class CaptureDamage(
      val room: String?,
      val surface: String?,
      val surfaceCategory: String?,
      val roomConfidence: Float,
      val surfaceConfidence: Float,
      val unparsed: String,
  ) : Command
  data class Note(val text: String) : Command
  data object EmptyNote : Command
  data class Unknown(val text: String) : Command
}

data class ParsedCommand(val command: Command, val transcript: String, val normalized: String)

/**
 * One command: a regex over the normalised transcript + a builder. Order matters (first match wins).
 * Patterns are anchored at the start so ordinary conversation that merely *contains* a keyword
 * ("we should capture the damage later") is ignored rather than acted on.
 */
class CommandSpec(val name: String, pattern: String, val build: (MatchResult, Vocabulary) -> Command) {
  val regex = Regex(pattern)
}

object CommandRegistry {
  private const val CAPTURE = "(?:capture|take|grab|get|shoot|snap)(?: the| a| an)?"

  val specs: List<CommandSpec> = listOf(
      CommandSpec("start_job", "^(?:start|begin|new|open) (?:a |the )?(?:new )?(?:job|walk ?through|inspection)\\b") { _, _ -> Command.StartJob },
      CommandSpec("end_job", "^(?:end|stop|finish|close|done with) (?:the )?(?:job|walk ?through|inspection)\\b") { _, _ -> Command.EndJob },
      CommandSpec("pause_job", "^pause(?: (?:the )?job)?$") { _, _ -> Command.PauseJob },
      CommandSpec("resume_job", "^(?:resume|continue|unpause)(?: (?:the )?job)?$") { _, _ -> Command.ResumeJob },
      CommandSpec("retake", "^(?:retake|re take|again|redo|try again|one more)$") { _, _ -> Command.Retake },
      CommandSpec("keep", "^(?:keep(?: it)?|skip|use it|accept|that's fine|thats fine|good enough)$") { _, _ -> Command.Keep },
      CommandSpec("status", "^(?:status|job status|how many)\\b") { _, _ -> Command.Status },
      CommandSpec("capture_nameplate",
          "^$CAPTURE (?:name ?plates?|data ?plate|rating plate|label|serial plate|main plate)\\b") { _, _ -> Command.CaptureNameplate },
      CommandSpec("capture_damage", "^$CAPTURE damages?\\b(.*)$") { m, vocab -> parseDamage(m.groupValues[1], vocab) },
      // "no ..." would catch some mis-heard "note"s but also everyday speech; a missed note is
      // repeated by the tech, a garbage note pollutes the record - so only "note"/"notes".
      CommandSpec("note", "^(?:add )?(?:a )?(?:note|notes)(?: that)?(?: (.+))?$") { m, _ ->
        val text = m.groupValues.getOrNull(1)?.trim().orEmpty()
        if (text.isEmpty()) Command.EmptyNote else Command.Note(text)
      },
  )

  private val FILLER = Regex("\\b(?:in|on|at|the|of|for|by|a|an|room)\\b")

  fun parseDamage(rest: String, vocab: Vocabulary): Command.CaptureDamage {
    val words = rest.trim().split(' ').filter { it.isNotBlank() }
    val surface = vocab.findSurface(words)
    // look for the room only outside the words used by the surface
    val roomWords = if (surface != null) words.filterIndexed { i, _ -> i < surface.start || i >= surface.end } else words
    val room = vocab.findRoom(roomWords)
    val used = mutableSetOf<String>()
    surface?.let { used += words.subList(it.start, it.end) }
    room?.let { used += roomWords.subList(it.start, it.end) }
    val unparsed = words.filter { it !in used }.joinToString(" ").replace(FILLER, "").trim().replace(Regex("\\s+"), " ")
    return Command.CaptureDamage(
        room = room?.canonical,
        surface = surface?.canonical,
        surfaceCategory = surface?.let { vocab.surfaceCategory[it.canonical] },
        roomConfidence = room?.confidence ?: 0f,
        surfaceConfidence = surface?.confidence ?: 0f,
        unparsed = unparsed,
    )
  }
}

class CommandParser(private val vocab: Vocabulary, private val specs: List<CommandSpec> = CommandRegistry.specs) {
  private val leadingFillers = Regex("^(?:(?:ok|okay|um|uh|hey|so|and|alright|right|please|fieldcapture|field capture)[ ,]+)+")

  fun normalize(transcript: String): String =
      transcript.lowercase()
          .replace('-', ' ')
          .replace(Regex("[^a-z0-9': ]"), " ")
          .replace(":", " ")
          .replace(Regex("\\s+"), " ")
          .trim()
          .replace(leadingFillers, "")
          .trim()

  fun parse(transcript: String): ParsedCommand {
    val norm = normalize(transcript)
    for (spec in specs) {
      val m = spec.regex.find(norm) ?: continue
      var cmd = spec.build(m, vocab)
      if (cmd is Command.Note && spec.name == "note") {
        // keep the tech's own wording (case, punctuation) for the note body
        cmd = Command.Note(originalTail(transcript, cmd.text))
      }
      return ParsedCommand(cmd, transcript, norm)
    }
    return ParsedCommand(Command.Unknown(norm), transcript, norm)
  }

  /** Recover the note text from the raw transcript ("Note: Subfloor soft..." keeps its casing). */
  private fun originalTail(raw: String, normalizedTail: String): String {
    val idx = Regex("(?i)\\bnotes?\\b[:,]?\\s*(?:that\\s+)?").find(raw)
    val tail = idx?.let { raw.substring(it.range.last + 1).trim() }
    return if (!tail.isNullOrBlank()) tail else normalizedTail
  }
}
