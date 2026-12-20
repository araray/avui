# Optional REPL adapter plugins

[![Loading trusted extensions](assets/diagrams/plugin.svg)](assets/diagrams/plugin.png)

AVUI can add line-editing bridges, completion sources, one-way shell-history
imports, and agent event streams without making any external adapter a core
dependency. A failed adapter is disabled with a diagnostic; the composer
continues as an ordinary unassisted editor.

In-process plugins are trusted code with the full authority of the AVUI
process. The standalone runner loads them only with explicit trusted stance,
from configured roots, before acquiring the terminal. Safe mode, validation,
inspection, layout explanation, and render-once output never import them.

## Application declaration

```yaml
application:
  profile: trusted
plugins:
  - name: com.example.repl
    version: ^1.0.0
    capabilities: []
    path: plugins/com.example.repl/com.example.repl.avui-repl-plugin.json
```

Run it with an explicit trust decision:

```console
avui run app.yaml --trust trusted --plugin-path ./plugins
```

`--hardened-plugins` disables root scanning. In that mode, every loadable
manifest must be named explicitly by a declaration `path`; programmatically
registered native packages remain available.

Relative declaration paths resolve from the source file that supplied the
declaration, including imported configuration fragments. A declaration names
a registered package; it never contains a Python module name, shared-library
symbol, or callable.

## Manifest

The implementation manifest is bounded JSON with schema
`avui.repl-adapter-plugin/v1`:

```json
{
  "schema": "avui.repl-adapter-plugin/v1",
  "name": "com.example.repl",
  "version": "1.2.3",
  "publisher": "com.example",
  "framework": ">=0.0.0 <1.0.0",
  "module": "adapter.py",
  "capabilities": [],
  "adapters": [
    {
      "name": "com.example.complete",
      "kind": "completion",
      "schema": {"type": "object", "additionalProperties": false},
      "capabilities": []
    }
  ]
}
```

Adapter kinds are `line-editing`, `completion`, `history-import`, and
`event-stream`. The package must register every adapter declared by the
manifest, exactly once. Registration is transactional: one malformed or
missing entry rejects the package without leaving partial registrations.

The package and adapter capability union must be declared by the application
and granted by its trusted profile. The loader also verifies the selected
package version, framework range, optional module digest, containing root,
file ownership, and group/world write permissions. It never searches ambient
Python or native library paths.

## Entrypoints

Python modules export:

```python
def avui_repl_adapter_plugin(api):
    api.register("com.example.complete", completion_factory)
```

Native modules export the C-linkage symbol
`avui_repl_adapter_plugin_v1(ReplAdapterPluginRegistrar&)`. This is an
exact-build C++ plugin entrypoint, not AVUI's future stable language-neutral C
ABI; native modules must be built for the matching AVUI toolchain and version.
Native applications may instead register a package entrypoint directly and
use `"module": "registered"`.

Factories receive JSON configuration validated against the adapter's manifest
schema. Completion adapters are installed into the agent-composer completion
registry. History adapters return entries for a sanitized, bounded, one-way
import; AVUI never writes a shell history file. Library hosts can create and
route line-editing and event-stream adapters through the same typed registry.

Discovery, module import, entrypoint, schema, and installation errors are
bounded diagnostics. They do not prevent the core application from starting.
