# Keep workers running

Run the [systemd user service](bloody-factory@.service) on an always-on Linux host under a dedicated account. Each service instance consumes one queue. The unit restarts failed workers and lets an active job finish during a normal stop.

## Upgrade from the previous release

Stop existing workers. Back up the entire state directory, including archives. The native CLI opens the same SQLite schema and defaults to the same location. Keep the same `BLOODY_HOME` and use an absolute path. Replace invocations of the old interpreter and script with `build/factory`. Rebuild, reinstall the unit and reload systemd before enabling workers. The old studio's in-memory jobs were never persisted.

## Install

Build with `make` and run the following from the checkout. Skip the symlink if this is already the checkout location.

```sh
install -d "$HOME/.local/share" "$HOME/.config/systemd/user"
install -d -m 700 "$HOME/.config/bloody-factory"
ln -sT "$PWD" "$HOME/.local/share/bloody-factory"
install -m 644 bloody-factory@.service "$HOME/.config/systemd/user/"
settings="$HOME/.config/bloody-factory/code.env"
test -e "$settings" || install -m 600 worker.env.example "$settings"
```

Edit `code.env` using [the example](worker.env.example). Set absolute paths and configure the CLI's non-interactive authentication for the service account. Model workers use the model settings alone. The key stays in the worker's private environment. Keep secrets out of the repo.

```sh
systemctl --user daemon-reload
systemctl --user enable --now bloody-factory@code.service
systemctl --user status bloody-factory@code.service
journalctl --user -u bloody-factory@code.service -f
```

For startup at boot and operation after logout, the host administrator can enable [lingering](https://www.freedesktop.org/software/systemd/man/latest/loginctl.html) for the service account with `loginctl enable-linger USERNAME`. Change `code` in both the settings filename and service instance to start a second queue. Restart the instance after changing its settings. Retire it with `systemctl --user disable --now bloody-factory@code.service`.

## Queue commands

| Task | Arguments to `build/factory` |
| --- | --- |
| Read a brief from stdin | `submit --queue code - < brief.txt` |
| Delay one hour | `submit --queue code --delay 3600 'Build a CSV viewer'` |
| Repeat six hours after each success | `submit --queue os --every 21600 --key audit-01 'Run make check and write results to audit.md'` |
| Inspect counts | `stats --queue code` |
| List recent jobs | `jobs --queue code --limit 10` |
| Pause new claims | `pause --queue code` |
| Resume | `resume --queue code` |
| Stop a job and its future repeats | `cancel JOB_ID` |
| Retry a failed job as a new one-off job | `retry JOB_ID` |

### Recovery and costs

- A repeated key with identical options returns the original job. A conflicting submission fails. Keys are scoped to a queue.
- Use `--attempts 1` for a single try. The default is three attempts. Failed jobs retry after five seconds, then ten, doubling to a five-minute cap. Set spending limits before enabling recurring model jobs.
- Recurrence stops on exhausted attempts, cancellation or unresolved review. Each successful occurrence gets a new ID. Cancelling any ID in the series stops the active occurrence.
- A worker renews a 30-second lease. After a crash another worker can reclaim the job when the lease expires. Keep external effects idempotent. Only the current owner can attach an archive.
- `worker --once` handles at most one due job. `--timeout` limits each attempt to 1,800 seconds by default. SIGTERM drains active work. Cancellation or timeout stops the attempt's process group. Agents must stay in the foreground.

### Storage and permissions

- Use local disk. The database and archives live under `~/.local/state/bloody-factory` or `BLOODY_HOME`. All producers and workers must share the same directory. Monitor disk space. History and archives persist, and a hard kill may leave a temporary attempt directory.
- CLI agents run with the worker account's permissions. A separate checkout provides no security boundary. Use trusted jobs and repositories, keep the agent's sandbox enabled and inspect the results before use.
- Agents receive `BLOODY_JOB_ID`, `BLOODY_ATTEMPT` and their usual environment with Git overrides and the Factory API key removed. Agent output goes to files. Standard output and diagnostics are discarded.
- Briefs fit 6,000 characters. CLI exports allow up to 1,000 files and 16 MiB. Model exports allow up to 16 UTF-8 files of 128 KiB each and 512 KiB combined. Generated code is never automatically published.
