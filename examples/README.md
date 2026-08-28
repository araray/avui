# Examples

Run the starter application from the repository root after building AVUI:

```sh
avui run examples/hello.yaml
```

If the Python package is not installed, use the native runner directly:

```sh
build/cpp/avui-run examples/hello.yaml
```

Press `Ctrl-X` or activate the Quit button to leave cleanly. Unknown
applications start in AVUI's restricted profile unless an explicit `--trust`
grant is provided.
