package com.fieldcapture

import com.fieldcapture.voice.Command
import com.fieldcapture.voice.CommandParser
import com.fieldcapture.voice.Vocabulary
import java.io.File
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class CommandParserTest {
  private val vocab = Vocabulary.parse(File("../../shared/config/vocabulary.json").readText())
  private val parser = CommandParser(vocab)

  private fun cmd(s: String) = parser.parse(s).command

  @Test fun nameplateVariants() {
    for (s in listOf("capture nameplate", "Capture name plate.", "OK capture the nameplate",
        "take a data plate", "capture name plates", "Um, grab the label")) {
      assertEquals(s, Command.CaptureNameplate, cmd(s))
    }
  }

  @Test fun damageWithRoomAndSurface() {
    val c = cmd("capture damage, kitchen, north wall") as Command.CaptureDamage
    assertEquals("kitchen", c.room)
    assertEquals("north wall", c.surface)
    assertEquals("wall", c.surfaceCategory)
    assertTrue(c.roomConfidence > 0.9f && c.surfaceConfidence > 0.9f)
  }

  @Test fun damageNaturalWordOrder() {
    val c = cmd("capture damage on the ceiling in the master bathroom") as Command.CaptureDamage
    assertEquals("master bathroom", c.room)
    assertEquals("ceiling", c.surface)
  }

  @Test fun damageFuzzyRoom() {
    val c = cmd("capture damage kitchin north wall") as Command.CaptureDamage   // ASR typo
    assertEquals("kitchen", c.room)
    assertTrue(c.roomConfidence < 0.9f)
  }

  @Test fun damageNoSlots() {
    val c = cmd("capture damage") as Command.CaptureDamage
    assertEquals(null, c.room)
    assertEquals(null, c.surface)
  }

  @Test fun notesKeepOriginalWording() {
    assertEquals(Command.Note("subfloor soft by the cabinet"), cmd("note: subfloor soft by the cabinet"))
    assertEquals(Command.Note("Subfloor soft by the cabinet."), cmd("Note Subfloor soft by the cabinet."))
    assertEquals(Command.Note("the T&P valve is dripping"), cmd("add a note that the T&P valve is dripping"))
    assertEquals(Command.EmptyNote, cmd("note"))
  }

  @Test fun lifecycle() {
    assertEquals(Command.StartJob, cmd("start job"))
    assertEquals(Command.StartJob, cmd("Start a new walkthrough"))
    assertEquals(Command.PauseJob, cmd("pause"))
    assertEquals(Command.ResumeJob, cmd("resume job"))
    assertEquals(Command.EndJob, cmd("end job"))
    assertEquals(Command.EndJob, cmd("finish the inspection"))
    assertEquals(Command.Keep, cmd("keep it"))
    assertEquals(Command.Retake, cmd("retake"))
  }

  /**
   * The app never mutes the mic while it talks, so the mic can hear our own prompts. That is safe
   * only because no prompt parses as a command - keep it that way when rewording prompts.
   */
  @Test fun promptsNeverParseAsCommands() {
    val prompts = com.fieldcapture.capture.QualityGate.PROMPTS.values.map { "$it Retaking." } + listOf(
        "Glasses not streaming. Capture not taken.", "No frame from the glasses. Capture not taken.",
        "Resuming your open job.", "Keep FieldCapture on screen. The glasses camera pauses when it is hidden.",
        "Saving the job. One moment.", "Job already running.", "No job running.", "No photo is waiting.",
        "Say note, then the note.", "Job is paused. Say resume job.",
        "Could not start the job. Phone storage problem.", "Job started.", "Paused.", "Already running.",
        "Camera is paused on the glasses. Tap the glasses, and keep the app on screen.", "Resumed.",
        "Job saved. 3 photos, 2 notes. 1 waiting to upload.", "No job. Glasses streaming.",
        "3 photos, 2 notes. All uploaded. Glasses streaming.", "Still saving. One moment.",
        "Nameplate saved.", "Damage, kitchen, north wall saved, flagged for review.", "Noted.",
        "Glasses disconnected. Reconnecting. Voice notes still save.", "Glasses reconnected.",
        "Camera paused. Tap the glasses.", "Glasses paused. Say resume job.",
        "Glasses camera permission needed. Check the phone.",
    )
    for (p in prompts) {
      // the whole prompt and every trailing run of sentences (a recogniser can split at a pause)
      val sentences = p.split(Regex("(?<=[.!?])\\s+")).filter { it.isNotBlank() }
      for (i in sentences.indices) {
        val tail = sentences.drop(i).joinToString(" ")
        assertTrue("prompt tail parses as a command: \"$tail\"", cmd(tail) is Command.Unknown)
      }
    }
  }

  @Test fun conversationIsIgnored() {
    for (s in listOf("we should capture the damage later", "no I don't think so",
        "the nameplate is behind the tank", "pause for a second while I check")) {
      assertTrue(s, cmd(s) is Command.Unknown)
    }
  }
}
