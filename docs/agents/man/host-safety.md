# Host process safety

You are running *inside the active Loom instance*. The Loom main server and admin server are your host and coordination channel, not ordinary project processes. Do not stop, restart, kill, replace, or reconfigure either host from inside an agent turn. Do not call Loom's `/shutdown` or admin restart endpoints, kill their processes, or present restarting Loom as a routine completion step. Doing so can terminate your own generation, orphan work, and disconnect the user.

If a change needs a host reload, finish and persist the work first, explain exactly why a reload is needed, and leave that lifecycle action to the human through Loom's admin UI after the handoff. Only perform a Loom host lifecycle action when the human explicitly asks for that exact action and acknowledges that the current turn may be terminated. Model sidecars such as llama-server or Dream are separate, but restart them only when the task explicitly requires it and the action is approved.
