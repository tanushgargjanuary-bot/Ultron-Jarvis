# UI boundary audit — issue #143

Question: is there one concrete defect worth extracting a UI component
for, or is the boundary already sound? Answer: **no concrete defect
found; nothing extracted.** The evidence, pinned mechanically by
`tests/test_ui_boundary_audit.py`:

## One QApplication

Exactly one `QApplication(` construction site exists in the app
surface (`ui.py`, `JarvisUI.__init__`), and it is instance-guarded:
`QApplication.instance() or QApplication(sys.argv)`. `main.py` never
constructs one. The event loop still runs where it always did:
`_RootShim.mainloop()` calls `app.exec()`, invoked from `main.main()`
on the main thread.

## Qt-main-thread ownership

Cross-thread access goes through `JarvisUI`, whose public methods
marked "Thread-safe" in their docstring — the exact marker
`core/code_checks.py` lists as the player API — split into:

- **12 signal-emitting methods** (`show_confirm`, `show_content`,
  `show_video`, …): each body is a single `self._win._<x>_sig.emit(...)`.
  Qt queues these to the GUI thread; late callbacks after teardown are
  dropped by Qt's connection rules, and the diag mailbox uses the same
  pattern (250 ms `QTimer` drain, #175).
- **4 delegations to pure-Python callees**, each verified to touch no
  Qt state:
  - `set_audio_level` → `HudCanvas.set_audio_level`: clamp + float
    store (`_live_amp`). The max-update is a benign race (worst case a
    cosmetic level is briefly stale).
  - `push_visemes` → `HudCanvas.push_visemes`: tuple merge/store only.
  - `start_camera_stream` → `MainWindow`: `threading.Event.clear()` +
    signal emit + worker-thread spawn.
  - `stop_camera_stream` → `MainWindow`: `threading.Event.set()`.

No "Thread-safe" method calls a widget mutator (`update`, `show`,
`setText`, …). The AST suite fails if a future edit adds one, or adds
a fifth unallowlisted delegation.

## What would change this verdict

A reproducible crash or corruption traced to cross-thread widget
access — e.g. adding a repaint to `HudCanvas.set_audio_level` from the
audio thread. Until such evidence exists, extraction would be churn
against a working boundary; the contract is now pinned instead.
