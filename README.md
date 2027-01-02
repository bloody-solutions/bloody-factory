# Bloody Factory

Queue coding jobs on one Linux host. Export a project or a patch against a Git commit as a ZIP.

[Architecture · C1 and C2](https://github.com/bloody-solutions/bloody-factory/blob/main/ARCHITECTURE.md) · [Queue commands and limits](OPERATIONS.md) · [Worker settings](worker.env.example) · [ZIP benchmarks](BENCHMARKS.md) · [CI](.github/workflows/check.yml)

## Offline demo

Build on 64-bit Linux with [Blood 0.0.30](https://github.com/anomalyco/blood/releases/tag/v0.0.30), Clang 19, Make and SQLite 3.38+ with JSON and development headers. Checks also need Git, curl, zip and unzip.

```
make check
build/factory submit --queue sample 'Build a Blood calculator'
build/factory worker --queue sample --once --demo
build/factory jobs --queue sample
```

The demo returns a fixed project. Use the job ID in `build/factory export JOB_ID -o calculator.zip`. After extraction, `blood run -- 20 22` prints `42`.

## Workers

- Share one local `BLOODY_HOME` across processes. Use one backend and repository per queue. Each worker handles one job at a time.
- For a one-off project, run `build/factory create 'Your brief'`. Use `--plan-only` for JSON or `--yes` for an unattended build.
- **Agent** · `build/factory worker --queue code --repo /path/to/checkout --agent /path/to/agent run`. The agent reads stdin in a fresh clone of HEAD. It runs with the worker's permissions. Keep its sandbox enabled.
- **Model** · Set `BLOODY_MODEL` and run `build/factory worker --queue code`. The default endpoint is `http://127.0.0.1:11434/v1`. Hosted models receive the brief, plan and generated files. Use an HTTPS `BLOODY_BASE_URL` and keep `BLOODY_API_KEY` private.
- Jobs get up to three attempts by default. Make external writes safe to repeat. Check `BASE_COMMIT` and review `changes.patch` before applying it.
