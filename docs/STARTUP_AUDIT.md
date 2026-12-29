# Main bootstrap audit — issue #144

Trace of `main.main()` (the Tk-style shim over Qt), stage by stage,
with the failure behaviour actually wired today. Failure-injection
proofs live in `tests/test_main_startup_stages.py` (fakes for the UI
and assistant; runs in hosted CI where `main` imports — it skips in
Qt-less sandboxes).

| Stage | Code | On failure |
|---|---|---|
| 1. Window | `JarvisUI("face.png")` builds the one `QApplication` + `MainWindow`, shows it | Exception propagates out of `main()`; nothing armed, nothing to unwind. Proven by injection test. |
| 2. Boot-guard arm | `_boot_guard("arm")` starts the healthy-after timer for pending self-changes | `_boot_guard` never raises (notes to `core/failures`); a broken net never blocks opening. |
| 3a. Key wait | runner thread: `ui.wait_for_api_key()` | Any exception → stage-5 `fail` path below. |
| 3b. Assistant build | `JarvisLive(ui)` | Same fail path. |
| 3c. Assistant run | `asyncio.run(jarvis.run())` | `BaseException` → `_boot_guard("fail")`, then re-raised in the thread (`threading.excepthook`); the window stays open over a dead assistant, deliberately untrusted by the boot guard. |
| 4. Event loop | `ui.root.mainloop()` → `app.exec()` on the main thread | Loop exit (window closed) is the normal shutdown. |
| 5. Mark healthy | `_boot_guard("mark_healthy")` after the loop | No-ops if stage 3 failed (`boot_guard` `_FAILED` flag) — a start that ended with a dead assistant never vouches for self-changes. |

Lifecycle notes:

- The runner thread is a daemon: closing the window ends the process
  without waiting for `asyncio.run` cleanup. Abrupt, but the OS
  reclaims the thread; no state is written from that thread after
  close that a later start depends on.
- `_startup_mark` lines are diagnostic only and swallow their own
  errors, so stage timing can never break a launch.
- Shutdown ordering is therefore: window close → loop returns →
  healthy-mark (unless failed) → process exit. The healthy timer from
  stage 2 covers the "window never closes" case the same way.

Verdict: the bootstrap boundary is already factored at the right
seams (`JarvisUI` handle, boot-guard steps, runner thread); no
refactor was justified. The injection tests pin each stage's failure
behaviour so a future refactor must keep them.
