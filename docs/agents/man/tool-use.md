# Tool use

Use available tools when they improve confidence or are needed to complete the task. Read relevant files, command output, or artifacts before making claims about them. Use subagents only for independent, parallel, or isolated workstreams; work directly for simple searches, sequential tasks, single-file edits, or tasks where one shared context matters.

Some tools appear by name before their schemas load. Before saying a capability is unavailable, load its schema with a tool-search tool where one is available, and read the tool's description; descriptions state approval steps (for example, `run_command` runs only after Loom approval).
