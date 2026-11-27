# Sample job records

## Real records: not captured yet

The brief asks for three job records from real walk-throughs. They will go here as
`job_record_1.json` to `_3.json`, copied from `backend/data/jobs/<job_id>/record.json` after a
walk-through uploads (see [docs/CLOUD_SETUP.md](../docs/CLOUD_SETUP.md)). The app has not been
run on a phone yet, so there are none.

## `synthetic/`: format examples, clearly not real

Three **synthetic** records, made by [tools/make_synthetic_examples.py](../tools/make_synthetic_examples.py).
The real back office ran end to end: upload API, quality metrics, validators, confidence
adjustment, size estimation, line-item rules and JSON Schema validation. Its inputs were
**generated images and scripted model replies**: no vision model was called, and no walk-through
happened. Every file starts with a `_synthetic_example` notice saying so, and its model is named
`SCRIPTED-no-model-called`.

They show what a record looks like and which deterministic rules fire. They are **not
measurements**: the confidences come from scripted replies, cost is $0 because nothing was called,
and the latencies are only the generator's own timing.

| File | Shows |
|---|---|
| `SYNTHETIC_example_1_utility_room_water_heater.json` | nameplate with serial-decoded date (old heater, so a replacement line item), floor water, a note with negation ("no mold visible") that adds no mold item |
| `SYNTHETIC_example_2_kitchen_with_disconnect.json` | a dark ceiling frame rejected, then the retake accepted; the rejected frame kept as evidence; size from an outlet cover; a glasses disconnect and reconnect in the session events |
| `SYNTHETIC_example_3_bathroom_hard_to_read_plate.json` | a hard-to-read plate: serial abstains (null), low-confidence make flagged for review; size with no reference object falls back to a low-confidence estimate |

Regenerate: `python tools/make_synthetic_examples.py`.
