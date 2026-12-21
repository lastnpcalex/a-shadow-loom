# Media jobs

This finite model owns the transition relation in `exo/runtime/media_state.py`,
the media repository's lease predicate, ambiguous-submission recovery and the
evidence-gated terminal repair of a rejected submission.
`tests/test_media_service.py` compares all 81 transition pairs and exercises
real SQLite fencing, cancellation and recovery. The oracle covers 18 fence
combinations, 18 recovery decisions and 18 confirmed-rejection repairs as well.

Terminal states have no outgoing transitions. Unknown submissions cannot be
claimed for replay, and an expired or stale worker cannot write. A repair is
not an ordinary transition: only confirmed rejection evidence may move an
unknown submission to `failed`, and the job never becomes claimable again.
These proofs do not establish provider idempotency, truthful billing, remote
cancellation, filesystem confinement against hostile OS processes, or native
tool execution.
Those boundaries need independent integration/decoder evidence. Run:

    C:\Python314\python.exe tools/check.py formal media_jobs
    C:\Python314\python.exe tools/check.py test --suite media
