# ADR-002 — Telegram client migration

Accepted 2026-12-21. Baseline `b9a5da487d46d175c4f883cf3372dd4c29725989`.

Use the official TDLib JSON interface through the pinned `tdjson` Python binding and retain the PyQt6 desktop application. The binding distributes native builds for macOS ARM64, Windows x64 and Linux x64/ARM64. It avoids requiring a local C++ toolchain or an additional asynchronous Telegram abstraction. Retaining Pyrogram leaves the project coupled to the old client and its session format. Directly building TDLib for every release would increase packaging and maintenance work.

Existing account authorizations use a different local session format. New TDLib authorizations therefore require user participation and an available OS credential store. Historic sessions are retained. A timed-out or partially completed delivery cannot reliably be inferred from the previous queue format; those records require manual examination before dispatching the same content again. Test and release environments must never be populated from production sessions.

Sources: [TDLib JSON interface](https://core.telegram.org/tdlib/docs/td__json__client_8h.html), [TDLib getting started](https://core.telegram.org/tdlib/getting-started), [tdjson distribution](https://pypi.org/project/tdjson/1.8.72/).
