"""AC-13 acceptance scenario pack: MCP adapter conformance (B07-S6).

Owns ``tests/acceptance/ac13_mcp/`` only. Every scenario runs through the
B06 F0 framework (``tests/acceptance/framework``) and emits one canonical
``avui.acceptance-result/v1`` record per run. The pack drives the real
Python ``avui.mcp`` adapter end to end, and the wire-parity scenario drives
the AVUI/C++ ``avui_adapters`` build through the committed C++ wire probe so
both implementations answer one shared script; transcripts and their diffs
are retained as committed fixtures (AVUI-MCP-015).
"""
