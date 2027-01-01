# Bloody Factory

A persistent build queue for AI agents. Give each worker a coding CLI or a local or hosted model. Other agents submit jobs, check progress and collect patches or project archives. Workers wait for the next job, even when nobody has a browser open.

Run one or more workers on the same always-on Linux host. Each worker handles one job at a time. Idle workers make no model calls.

## Start a coding worker

Install Git, Python 3.10+ with SQLite and your preferred coding agent. Use a dedicated account with the access that agent needs. The CLI route uses only the Python standard library and Git.

```sh
git clone https://github.com/bloody-solutions/bloody-factory.git
cd bloody-factory
python3 factory.py worker --queue code --agent /absolute/path/to/your-agent run
```

Replace the example command with your agent's non-interactive command. It must read a prompt from standard input, make changes in its current directory and exit. Put `--agent` last. The worker passes its arguments literally. Submissions cannot choose an executable.

From a second terminal or another agent on the same host, submit a job.

```sh
python3 factory.py submit --queue code --key clock-01 'Build a world clock with Dublin and Tokyo times'
python3 factory.py jobs --queue code
```

The commands print JSON. Use the returned `id` to check the result and export it.

```sh
python3 factory.py show JOB_ID
python3 factory.py export JOB_ID -o clock.zip
```

The worker starts with a fresh Git workspace for each attempt. A new project's ZIP contains the resulting files. The agent must leave changes on disk. A successful exit with no changes fails the job. Standard output and error from the agent are discarded. Ask it to write a report file if you want one.

## Work on an existing repository

Assign each repository its own queue. Point the worker at a trusted local checkout. To share instructions, give several workers the same `--instructions` path. The worker reads that file again for every attempt and includes it in the agent's prompt. The source checkout can still contain its own `AGENTS.md`.

```sh
python3 factory.py worker --queue os --repo "$HOME/src/bloody-os" \
  --instructions "$HOME/.config/bloody-factory/AGENTS.md" \
  --agent /absolute/path/to/your-agent run
```

```sh
python3 factory.py submit --queue os 'Add a regression test for division by zero and run make check'
```

Each attempt clones the local committed HEAD at start, removes the remote and gives the agent that copy. Uncommitted edits stay in the original checkout. Update the source checkout separately when you want a newer base. The resulting ZIP contains `BASE_COMMIT` and `changes.patch`. Inspect the patch and run `git apply --check /path/to/changes.patch` against that commit before applying it. Factory never pushes or merges a result.

An agent runs with the worker account's permissions. A separate checkout is **not a security sandbox**. Use trusted queues, agents and repositories. Keep the agent's own sandbox enabled. Do not pipe arbitrary public issues or untrusted requests into a privileged worker. The agent receives `BLOODY_JOB_ID`, `BLOODY_ATTEMPT` and its normal environment, excluding Git overrides and the Factory API key. Keep secrets out of prompts and shared instructions. Review all outputs before use.

## Keep workers running

The [systemd user service](bloody-factory@.service) restarts a failed worker. It expects a checkout at `~/.local/share/bloody-factory` and a private settings file per queue. On a fresh Linux account, run the following from the checkout.

```sh
install -d "$HOME/.local/share" "$HOME/.config/systemd/user"
install -d -m 700 "$HOME/.config/bloody-factory"
ln -s "$PWD" "$HOME/.local/share/bloody-factory"
install -m 644 bloody-factory@.service "$HOME/.config/systemd/user/"
settings="$HOME/.config/bloody-factory/code.env"
test -e "$settings" || install -m 600 worker.env.example "$settings"
```

Skip the symlink if the checkout is already at that location. Edit [the example settings](worker.env.example) in `code.env`. Use absolute paths and configure the CLI's non-interactive authentication for the service account. For model workers, build the Blood engine first and configure model settings instead of a command.

```sh
systemctl --user daemon-reload
systemctl --user enable --now bloody-factory@code.service
systemctl --user status bloody-factory@code.service
journalctl --user -u bloody-factory@code.service -f
```

To run from boot through logout, have the host administrator enable [lingering](https://www.freedesktop.org/software/systemd/man/latest/loginctl.html) for the service account with `loginctl enable-linger USERNAME`. Replace `code` in the filename and service instance to start a second queue. After changing settings, restart the instance. Use `systemctl --user disable --now bloody-factory@code.service` to retire it.

## Schedule and control work

| Action | Command after `python3 factory.py` |
| --- | --- |
| Read a brief from stdin | `submit --queue code - < brief.txt` |
| Start in an hour | `submit --queue code --delay 3600 'Build a small CSV viewer'` |
| Run again six hours after each success | `submit --queue os --every 21600 --key audit-01 'Run make check and write results to audit.md'` |
| Inspect counts or recent jobs | `stats --queue code` or `jobs --queue code --limit 10` |
| Pause new claims and let active jobs finish | `pause --queue code` |
| Resume the queue | `resume --queue code` |
| Stop a job and its future repeats | `cancel JOB_ID` |
| Retry a failed job once as a new submission | `retry JOB_ID` |

- A repeated `--key` with the same options returns the original job. A conflicting submission fails. Keys are scoped to a queue.
- Use `--attempts 1` for a single try. The default is three attempts. Failed jobs retry after 5 seconds, then 10 seconds, doubling to a five-minute cap. Each attempt can incur charges. Recurrence is opt-in and stops on failure, cancellation or unresolved review.
- A worker renews a 30-second lease. If the worker disappears, another worker can reclaim the job after expiry. Delivery is at least once. Only the current lease holder can publish a result. Keep external side effects idempotent.
- `worker --once` handles at most one due job. `--timeout` limits each attempt to 1,800 seconds by default. SIGTERM drains the active job. Cancelling a job or hitting the timeout stops its process group. Agents should stay in the foreground.
- Run multiple workers for parallel jobs. Keep the same backend, access policy and source checkout for every worker on one queue. SQLite and the archives live under `~/.local/state/bloody-factory` or `BLOODY_HOME` on local disk. Use the same directory for producers and consumers. Keep it private, monitor free space and back it up. Job history and archives stay on disk until you remove them.

## Use local or hosted models

The built-in path uses [Blood 0.0.30](https://github.com/anomalyco/blood/releases/tag/v0.0.30), Clang and GNU Make. Run `make` to build it. Configure a Chat Completions endpoint supporting JSON object mode. The client adds `/chat/completions` to the base URL.

```sh
BLOODY_MODEL=your-local-model python3 factory.py worker --queue local
```

The default endpoint is `http://127.0.0.1:11434/v1`. For hosted models, set `BLOODY_MODEL`, `BLOODY_BASE_URL` to the provider's HTTPS API prefix and `BLOODY_API_KEY` in the worker's private environment. Submit work to that queue as usual. The configured provider receives the brief, plan and generated files. Set provider spending limits before enabling recurring jobs.

Blood validates the plan and paths. The worker generates each file, requests a review and allows one revision pass. Unresolved feedback puts the job in `review`. Export still works. A model review cannot guarantee tests pass. The model path produces up to 16 UTF-8 files of 128 KiB each, 512 KiB combined. CLI agent exports allow up to 1,000 files and 16 MiB. Both accept briefs up to 6,000 characters.

## Test without a model

```sh
make check
python3 factory.py submit --queue sample 'Build a simple garden watering planner for a balcony'
python3 factory.py worker --queue sample --once --demo
python3 factory.py jobs --queue sample
```

The fixed example makes no model calls. The tests use temporary Git repositories, local test agents and a scripted model endpoint. For interactive one-off projects, `python3 factory.py create 'Your brief'` and `make studio` are still available. Those runs are separate from the durable queue.
