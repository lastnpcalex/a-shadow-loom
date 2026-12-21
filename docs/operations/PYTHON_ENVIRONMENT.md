# Warning repairs — 2026-10-05

These repairs address the warnings and baseline test failures recorded during
Search Space validation. The shared interpreter is `C:\Python314\python.exe`;
its installed packages span global and user site-packages.

| Finding | Cause | Repair |
| --- | --- | --- |
| Pandas / NumPy dependency conflict | NumPy 2.2.6 and 2.5.3 metadata both existed; imports used 2.5.3, but pip selected 2.2.6. Pandas 3.0.0 requires NumPy >=2.3.3 on Python 3.14. | Reinstalled NumPy 2.5.3; one metadata record remains and agrees with imports. |
| OpenCV / NumPy incompatibility | OpenCV 4.12.0.88 required NumPy <2.3, conflicting with Pandas on this interpreter. | Updated OpenCV to 4.14.0.94, which accepts NumPy >=2 on Python >=3.9. |
| TorchAudio dependency conflict | TorchAudio 2.10.0 required Torch 2.10.0; this environment has Torch 2.12.1. | Updated TorchAudio to 2.11.0 while retaining Torch 2.12.1+cpu and TorchVision 0.27.1. |
| `RequestsDependencyWarning` | Requests 2.32.5 rejected installed Chardet 7.4.3. Its warning names several dependencies together; urllib3 and charset-normalizer were already supported. | Updated Requests to 2.34.2, which accepts Chardet <8. |
| Deprecated WebSocket imports | Uvicorn's automatic backend chooses `websockets.legacy`, including the deprecated `WebSocketServerProtocol`. | Explicitly select `websockets-sansio` in main/admin startup and isolated WebSocket fixtures; require Uvicorn >=0.45.0. |
| Two Goose settings test failures | The fixtures enabled parallel agents but expected conversation-level settings to change. Production keeps those selections per run. | Test both serial persistence and parallel isolation, including real lane admission/release for effort selection. |
| SQLite `ResourceWarning` during stricter adapter tests | Goose's context-limit synchronization and its test used SQLite's transaction context manager without closing the connection. | Explicitly close handles on success and early returns; verify handle release in the existing test. |
| Windows socket `ResourceWarning` and test-server teardown timeout | A peer reset during Proactor socket shutdown skips close/detach. The old server workarounds swallowed the exception without finishing cleanup. | Replace both workarounds with idempotent `exo/core/asyncio_compat.py` cleanup, active for CLI and imported apps. Protocol errors and unexpected OS errors still propagate. |
| Remaining offline browser socket warning | Optional model discovery still contacted the real local service on port 8000 across disposable test event loops. | Give controlled browser fixtures local/Dream discovery doubles; explicit native fixtures retain real probes. |

TorchAudio 2.11 uses PyTorch's stable ABI and supports Torch >=2.11, including
later releases; it does not require a numerically matching Torch version.
See the [official TorchAudio compatibility statement](https://github.com/pytorch/audio#installation).
Native resampling, spectrogram computation and TorchVision NMS passed against
the retained Torch installation.

Uvicorn added SansIO keepalive pings in 0.44. Version 0.45 also restores HTTP
shutdown behavior changed in 0.44, so the project requires >=0.45.0.
See the [Uvicorn release notes](https://uvicorn.dev/release-notes/).
Main's existing 20-second ping interval/timeout remain in place; admin retains
Uvicorn's 20-second defaults. Deflate compression and message-size limits remain
enabled. Real frame tests cover fragmented text, binary messages, successful
keepalive, an unanswered ping closing with 1011, and an oversized message closing
with 1009. Browser regressions exercise Loom's actual WebSocket route.

## Reproducing and checking the shared package repair

The package changes happened outside Git. This command records the exact wheels
used; it is not a complete environment lock or a recommendation to replace a
different machine's Torch installation. Dependencies were checked before using
`--no-deps`, and `pip check` passed after installation.

```powershell
C:\Python314\python.exe -m pip install --only-binary=:all: --no-deps --force-reinstall numpy==2.5.3 opencv-python==4.14.0.94 requests==2.34.2 torchaudio==2.11.0 uvicorn==0.45.0
C:\Python314\python.exe -m pip check
C:\Python314\python.exe -W error -c "import requests, numpy, pandas, cv2, torch, torchvision, torchaudio, uvicorn"
C:\Python314\python.exe -m pytest tests/test_asyncio_compat.py tests/test_websocket_transport.py tests/test_goose_acp.py -q -W error
```

The project requirements now enforce the Requests and Uvicorn minimums. OpenCV,
Pandas and TorchAudio remain optional shared tooling, rather than new mandatory
Loom dependencies. FastEmbed 0.6.1 and Pillow 11.3.0 were retained. Pandas
arithmetic, OpenCV conversion/resizing, Pillow resizing, MoviePy import and
cached BGE inference also passed with warnings treated as errors.

Neither running Loom host was stopped or restarted. Fresh test processes used
the repaired environment; existing processes can retain already-imported code.
The startup backend selection and complete Windows cleanup take effect on a
later human-controlled host reload. No live conversation database was used for
validation.
