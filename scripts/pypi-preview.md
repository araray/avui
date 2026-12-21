# AVUI · terminal interfaces in Python and YAML

[![A capivara in the hills, drawn in terminal cells with AVUI](https://raw.githubusercontent.com/araray/avui/@TAG@/docs/assets/screens/pampa.png)](https://x-y.dev/projects/avui/)

Build live dashboards, keyboard-driven forms and agent consoles. AVUI
includes a Python library, an `avui` command that runs YAML and JSON
screens, and a headless backend for testing. The Python runner works
without a C++ build.

[First screen](https://x-y.dev/projects/avui/start/) ·
[35 illustrated controls](https://x-y.dev/projects/avui/components/) ·
[Python API](https://github.com/araray/avui/blob/@TAG@/docs/reference/api-python.md) ·
[Wairu NEXT in action](https://x-y.dev/projects/wairu/next/)

## Install the release candidate

Use Python 3.11 or newer. The example below uses a POSIX shell.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install "avui==@VERSION@"
avui version
```

## Your first frame

Save this as `hello.yaml` or [download the example](https://raw.githubusercontent.com/araray/avui/@TAG@/examples/hello.yaml).

```yaml
schema: avui.app/v1
application: {name: Hello, id: org.example.hello, profile: core}
keymaps:
  - {key: Ctrl+X, command: command:app.quit}
views:
  main:
    children:
      - type: stack
        id: root
        children:
          - {type: label, id: greeting, text: "Hello from AVUI"}
          - {type: button, id: quit, text: Quit, command: command:app.quit}
```

```sh
avui validate hello.yaml
avui explain-layout hello.yaml --widget '#greeting'
avui run hello.yaml --render-once
```

Remove `--render-once` in a terminal to interact with the screen.
Press **Ctrl+X** to exit. For live data, try the
[dashboard guide](https://x-y.dev/projects/avui/yaml/). Read any command
providers before granting trust to a document.

## Explore further

- [Offline component book](https://github.com/araray/avui/releases/download/@TAG@/avui-@TAG@-examples.zip) with 42 runnable YAML files and a searchable gallery.
- [Python applications](https://github.com/araray/avui/tree/@TAG@/examples/python) with providers, bindings, worker handoff and keyboard input.
- [Agent console guide](https://x-y.dev/projects/avui/agents/) for transcripts, tools, approval prompts and progress views.
- [C++17 implementation](https://github.com/araray/avui/tree/@TAG@/cpp) with a native runner for the same screen documents.

Released under the [MIT license](https://github.com/araray/avui/blob/@TAG@/LICENSE).
