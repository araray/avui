# Examples

The gallery has two parts:

- declarative applications, which exercise the standalone runner and execute
  real commands;
- small C++ and Python programs, which consume AVUI as an embedded library.

All commands below are run from the repository root.

## Declarative gallery

| File | Command source | Layouts demonstrated |
|---|---|---|
| [`hello.yaml`](hello.yaml) | static provider | Frame + Label + Button |
| [`declarative/process_monitor.yaml`](declarative/process_monitor.yaml) | `ps` | Grid + Table + StatusBar |
| [`declarative/disk_usage.yaml`](declarative/disk_usage.yaml) | `df` | Dock + Table + StatusBar |
| [`declarative/git_activity.yaml`](declarative/git_activity.yaml) | `git log` | Stack + Split + Table |
| [`declarative/environment_browser.yaml`](declarative/environment_browser.yaml) | `env` | Flex + Table + StatusBar |
| [`declarative/user_accounts.yaml`](declarative/user_accounts.yaml) | `getent passwd` | Grid + Stack + Table |
| [`declarative/live_stream.yaml`](declarative/live_stream.yaml) | finite Python JSONL producer | Split + streaming Table |

Run the starter without extra permissions:

```sh
build/cpp/avui-run examples/hello.yaml
```

Command providers are executable application content, so gallery dashboards
need an explicit trusted grant. Each example uses an argv array rather than a
shell command and keeps output/queues bounded:

```sh
build/cpp/avui-run examples/declarative/process_monitor.yaml --trust trusted
build/cpp/avui-run examples/declarative/live_stream.yaml --trust trusted
```

An installed Python runner uses the same application files:

```sh
avui run examples/declarative/disk_usage.yaml --trust trusted
```

Inspect a layout without executing its provider:

```sh
build/cpp/avui-run examples/declarative/git_activity.yaml \
  --explain-layout --format json
```

`--render-once` validates and paints without activating providers, so a
command-backed table is intentionally empty in that mode. Run interactively to
see live output. The examples assume the named POSIX/Linux commands are
installed; `git_activity.yaml` also expects the current directory to be a Git
repository. Press `Ctrl-X` to quit any interactive example.

## Python library examples

| File | Public API demonstrated |
|---|---|
| [`python/headless_backend.py`](python/headless_backend.py) | Transactional headless rendering and frame inspection |
| [`python/provider_fanout.py`](python/provider_fanout.py) | Providers, subscriptions, application queue, and virtual time |
| [`python/command_registry.py`](python/command_registry.py) | Typed semantic commands, handlers, invocation, and correlation |
| [`python/tag_queries.py`](python/tag_queries.py) | Type registry, compiled tag selectors, and reusable matching |

Run any script against the source checkout:

```sh
PYTHONPATH=python python examples/python/headless_backend.py
PYTHONPATH=python python examples/python/provider_fanout.py
PYTHONPATH=python python examples/python/command_registry.py
PYTHONPATH=python python examples/python/tag_queries.py
```

## C++ library examples

| File | Public API demonstrated |
|---|---|
| [`cpp/headless_backend.cpp`](cpp/headless_backend.cpp) | Linking `avui_core`, transactional headless output, and inspection |
| [`cpp/declarative_host.cpp`](cpp/declarative_host.cpp) | Parsing an in-memory application and driving the embedded declarative runtime host |

Examples build by default through `AVUI_BUILD_EXAMPLES`:

```sh
scripts/configure.sh
cmake --build build --target \
  avui-example-headless avui-example-declarative-host
build/cpp/avui-example-headless
build/cpp/avui-example-declarative-host
```

The C++ binaries and native validation of every declarative dashboard are
registered with CTest. The Python suite also runs every Python example in a
clean subprocess and validates the complete declarative gallery against the
generated application schema.
