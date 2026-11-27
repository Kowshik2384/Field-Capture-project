# eval/

`labels.jsonl`: one JSON object per line, one per frame (or spoken note):

```json
{"id": "nameplate_cap_3f2a9c", "kind": "nameplate", "split": "test",
 "file": "dataset/nameplate_cap_3f2a9c.jpg", "source": "stream_frame",
 "lighting": "low", "usable": true, "unusable_reasons": [],
 "truth": {"make": "Racold", "model": "ETERNO 2 25L", "serial": "1234567890", "manufacture_date": "2019-06"},
 "meta": { "...": "capture metadata copied from the app (OCR blocks, voice slots)" }}
```

- `kind`: `nameplate` | `damage` | `note` | `other` (other = gate-only frames)
- `split`: `tune` (thresholds only) | `test` (reported numbers). Assigned by `import_captures.py` from a hash of the id.
- `usable`: could an estimator use this frame? `unusable_reasons` ⊆ `dark, blur, glare, no_text, cut_off, too_far, framing`
- `truth` values are exactly what is printed / measured. Use `null` for "not on the plate / not legible", which makes abstaining the correct answer. Damage `damage_type` may be a list of acceptable answers. `size_sqft` = tape-measured width × height / 144.
- Notes: `"kind": "note", "note_text": "..."` (what the recognizer produced), truth keys `category, component, condition, location`.

`failure_notes.json`: `{"<id>.<field>": "verified cause"}`, used to replace the auto-guessed cause in the worst-failures table after you look at the frame.

`cache/`: model responses keyed by content hash (commit it, so `--cache-mode replay` works for reviewers).
`results/`: generated outputs.
