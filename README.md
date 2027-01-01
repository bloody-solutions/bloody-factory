# Bloody Factory

Run a persistent queue for coding agents and local or hosted models. Agents submit briefs, collect patches and schedule repeat work through one native Blood executable.

## Build

Use 64-bit Linux, [Blood 0.0.30](https://github.com/anomalyco/blood/releases/tag/v0.0.30), Clang 19, Make and SQLite 3.38+ with JSON support and development headers. Install Git for coding agents, curl for model calls and Info-ZIP zip and unzip for testing and benchmarking.

```sh
git clone https://github.com/bloody-solutions/bloody-factory.git
cd bloody-factory
make
make check
build/factory --help
```

All application code, tests and benchmarks are Blood. The binary links to the system SQLite library. The [build checks](.github/workflows/check.yml) use the organisation's shared workflow.

## Try a complete build offline

```sh
build/factory submit --queue sample 'Build a Blood calculator'
build/factory worker --queue sample --once --demo
build/factory jobs --queue sample
```

Use the returned job ID in `build/factory export JOB_ID -o calculator.zip`. Extract it and run `blood run -- 20 22` inside the project. It should print 42. The demo uses a fixed Blood project and makes no network requests.

## Connect a coding agent

Put the agent's non-interactive command last. It reads a prompt on standard input, works in its current directory and exits. Replace the example executable and arguments with your agent's command.

```sh
build/factory worker --queue code --agent /absolute/path/to/your-agent run
```

From another terminal on the same host, submit a job. Each command prints JSON.

```sh
build/factory submit --queue code --key clock-01 'Build a world clock in Blood'
build/factory jobs --queue code
build/factory show JOB_ID
build/factory export JOB_ID -o clock.zip
```

The worker runs one job at a time and waits for more. Start several workers for parallel jobs. Keep the same backend and repository for all workers on a queue. Workers make no model calls while idle.

To work on a repository, set a local checkout and an optional shared instructions file. Each attempt reads the instructions again, clones committed HEAD into a new workspace and removes the remote.

```sh
build/factory worker --queue os --repo "$HOME/src/bloody-os" \
  --instructions "$HOME/.config/bloody-factory/AGENTS.md" \
  --agent /absolute/path/to/your-agent run
```

Update the local checkout separately when you want a new base. The ZIP contains `BASE_COMMIT` and `changes.patch`. Inspect the patch and run `git apply --check /path/to/changes.patch` against that commit. Factory leaves the original checkout alone.

## Connect a model

```sh
BLOODY_MODEL=your-model build/factory worker --queue local
build/factory submit --queue local --kind app 'Build a unit converter in Blood'
```

Run those commands in separate terminals. The default endpoint is `http://127.0.0.1:11434/v1`. For hosted models, set `BLOODY_MODEL`, `BLOODY_BASE_URL` and `BLOODY_API_KEY` in the worker's private environment. Use an HTTPS Chat Completions API prefix with JSON object mode. The transport adds `/chat/completions`.

The model receives the brief, plan and generated files. Factory validates paths and asks for a review. If one round of revisions leaves open issues, the job enters `review` and the ZIP remains available. A model review cannot guarantee correctness.

For a one-off project, run `build/factory create 'Your brief'`. Use `--plan-only` for JSON, or `--yes` for an unattended build. The interactive CLI replaces the former web studio.

## Operations

- [Keep workers running](OPERATIONS.md) covers service installation, upgrades, retries and limits.
- [Benchmark results](BENCHMARKS.md) compare the Blood ZIP writer with Info-ZIP on the same input.
- [Agent instructions](AGENTS.md) link to our shared engineering guidelines.
