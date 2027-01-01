# Bloody Factory

Turn a brief into a project you can inspect, edit and keep. Bloody Factory proposes a file list, waits for your approval, writes each file and asks the model to review the result. Download the project as a ZIP from the local studio or use the command line.

Use it for small apps, websites, documents, data sets, SVG designs and systems projects. The Blood engine handles the prompts, file rules and review decisions. Python connects to local or hosted models and serves the studio.

## Try it without a model

On Linux, install [Blood 0.0.30](https://github.com/anomalyco/blood/releases/tag/v0.0.30) with Clang, GNU Make and Python 3.10 or later. No Python packages are needed.

```sh
git clone https://github.com/bloody-solutions/bloody-factory.git
cd bloody-factory
make studio
```

Open [the studio](http://127.0.0.1:8765/). Choose **Plan demo**, check the three files, then select **Build project** and **Download ZIP**. Extract the archive and open `index.html` to try the balcony watering planner.

The offline demo uses a fixed example. It exercises planning validation, file inspection and export with no model requests. To create your own project, stop the studio with Ctrl+C and choose a model.

## Connect a model

Use an OpenAI-compatible Chat Completions endpoint with JSON object mode. Give the API prefix only. The client adds `/chat/completions`. Choose a model with enough context for the brief, plan and generated files together.

**Local model.** Start your local server, then replace `your-model` with an installed model name.

```sh
BLOODY_MODEL=your-model make studio
```

The default API base is `http://127.0.0.1:11434/v1`. Set `BLOODY_BASE_URL` to change it. Plain HTTP is limited to loopback.

**Hosted model.** In Bash, replace the example URL and model with your provider's values. Enter the key at the hidden prompt. Keep it out of the brief and repository.

```bash
export BLOODY_BASE_URL=https://api.example.com/v1
export BLOODY_MODEL=your-model
read -rs -p 'API key? ' BLOODY_API_KEY
export BLOODY_API_KEY
make studio
unset BLOODY_API_KEY
```

Planning sends your brief and project type to the configured endpoint. Building sends the plan and project files too. A hosted service may charge for each request. Planning takes one request. For N files, generation and review take N + 1 more, with up to another N + 1 for one round of revisions. If the second review still finds problems, the studio displays them alongside the download.

## Command line

Run `make` once. The CLI reads the same environment variables. Use `--plan-only` for JSON output, or leave it off to review the proposal interactively.

```sh
python3 factory.py create 'Design an accessible SVG icon set for a weather station' --kind design --plan-only
python3 factory.py create 'Write a CSV sample and a data dictionary for a bicycle counter' --kind data -o bikes.zip
python3 factory.py create - --kind app --yes -o app.zip < brief.txt
python3 factory.py demo -o balcony.zip
```

The CLI refuses to overwrite an existing archive. Exit code 3 means the archive was saved with unresolved review feedback. A new invocation starts a new plan.

## Scope and checks

- The studio binds to `127.0.0.1`. Use `python3 factory.py studio --port 0` to choose a free port. It keeps up to eight jobs in memory. Download your files before closing the server.
- A brief fits 6,000 characters. Each project has 1 to 16 UTF-8 text files, up to 128 KiB each and 512 KiB combined. Binary products need source files and separate build tools. A model's context window may impose lower limits.
- [Blood](plan.blood) checks relative paths, case collisions and review targets. The host displays source as text and never runs model output. A model review can miss defects. Inspect and test generated code before running it.
- Run `make check` for Blood type checking, lint, 10 Blood tests and 18 Python tests. The suite uses a scripted loopback model to exercise planning, generation, correction, a second review and ZIP export. It needs no model credentials.

Other Bloody Solutions projects include [Bloody Linux](https://github.com/bloody-solutions/bloody-linux) and [Bloody OS](https://github.com/bloody-solutions/bloody-os).
