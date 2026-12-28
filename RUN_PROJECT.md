# Run AS400 Documentation on Windows

For your first run, follow steps 1–4 with the included CLMAPP sample. This creates a searchable website from synthetic IBM i source without Azure calls. Use step 6 if you want Azure OpenAI analysis.

## 1. Open the repository

In VS Code, open the AS400-Documentation folder and choose **Terminal → New Terminal**. Select **PowerShell**. Run each block in order in the same terminal. If you opened PowerShell separately, change to the project folder first. Adjust the example path for your machine.

~~~powershell
Set-Location 'C:\Sai\AS-400_docmentation_new\AS400-Documentation'
Test-Path .\requirements.txt
Test-Path .\AS400_CLMAPP_Synthetic_Source.zip
~~~

Both checks should print `True`. Keep the sample ZIP compressed.

## 2. Set up the tools once

Python runs the CLI, Doxygen builds the site and Graphviz draws diagrams. Check what you have.

~~~powershell
py -3.12 --version
doxygen --version
dot -V
~~~

If a command is missing, install the corresponding tool. With Windows Package Manager, use the matching line below. If several packages appear, select the official package by its ID using `winget install --id <ID> -e`.

~~~powershell
winget install --id Python.Python.3.12 -e
winget install --name Doxygen -e
winget install --id Graphviz.Graphviz -e
~~~

After installation, restart PowerShell or VS Code, return to step 1 and repeat the version checks. If the renderers are installed outside PATH, see troubleshooting below.

Create the project's isolated Python environment and install its libraries. The initial installation needs internet access.

~~~powershell
if (!(Test-Path .\.venv\Scripts\python.exe)) {
    py -3.12 -m venv .venv
}
.\.venv\Scripts\python.exe --version
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m app.cli --help
~~~

Expect Python 3.12 and a list of CLI commands. The examples call the environment's Python directly, so you can skip activation.

## 3. Generate the sample documentation

Run this block from the repository root. The first three lines configure this terminal. The last line creates a new project each time. To continue an existing project, use step 5.

~~~powershell
$env:APP_MODE='local'
$env:AGENT_RUNTIME='deterministic'
$env:APP_DATA='\\?\' + (Join-Path $PWD.Path '.runtime\offline')
.\.venv\Scripts\python.exe -m app.cli run AS400_CLMAPP_Synthetic_Source.zip --name CLMAPP --interactive --port 8031 --timeout 14400
~~~

- `local` stores the project on this computer. `deterministic` runs offline validation without model requests.
- `APP_DATA` points to the source snapshot, checkpoints and outputs. Keep the Windows extended path prefix to support long cache filenames on a local drive.
- `--interactive` starts the review workflow. `--timeout 14400` allows up to four hours of waiting.
- Save the **project ID** printed after `project`. The separate run ID identifies one execution.

Assembly can take several minutes with no new terminal output while Graphviz renders diagrams. To check progress, open a second PowerShell terminal in the repository root and run the following for the offline sample. Leave the first terminal running.

~~~powershell
$env:APP_MODE='local'
$env:AGENT_RUNTIME='deterministic'
$env:APP_DATA='\\?\' + (Join-Path $PWD.Path '.runtime\offline')
$project = Read-Host 'Paste the project ID from the first terminal'
$state = .\.venv\Scripts\python.exe -m app.cli status $project | ConvertFrom-Json
$state | Select-Object status, phase, revision
~~~

### Watch live progress

For a running Azure project, open a second PowerShell terminal in the repository root. For offline runs change `direct` to `deterministic` and use the original `.runtime\offline` directory.

~~~powershell
$env:APP_MODE = 'local'
$env:AGENT_RUNTIME = 'direct'
$env:APP_DATA = '\\?\' + (Join-Path $PWD.Path '.runtime\direct')
$project = Read-Host 'Paste the project ID'
.\.venv\Scripts\python.exe -m app.cli status $project --watch
~~~

The watcher prints one status line every 15 seconds until review or another stop. Ctrl+C in this terminal stops only the watcher. Cache counts include earlier attempts and revisions in this project. They can stay unchanged during a long request or cache reuse. A queued project may need `resume` if the worker has exited.

Local runs and resumes show progress in the original terminal using local time. For example, `[08:30:12] [RUNNING] [ANALYSIS]      A2 | Batch 4 | Request started`. Batch labels can restart for each group of requests. A heartbeat every 30 seconds means the phase is still open. It does not confirm Azure has responded. Progress lines are displayed only in the terminal. No log file is created. Plain `status` and the final CLI report still use JSON.

## 4. Review the site

Wait for the draft review prompt. Keep PowerShell open and visit [http://127.0.0.1:8031/](http://127.0.0.1:8031/). Check the business rules, diagrams, source links and coverage report.

Type one answer at a time **at the CLI prompt** and press Enter.

| Your goal | What to type |
| --- | --- |
| Save for later | `leave` |
| Request changes | `reject` and provide the reason when prompted |
| Accept the reviewed revision | `approve` |
| Publish the approved version locally | `proceed` at the next prompt |

Use **Ctrl+C** to stop the running viewer. Keep the data directory so you can reopen the project.

## 5. Resume, reopen or export

In a new PowerShell window, return to the repository root. Restore the same runtime and data directory as the original run. For Azure projects use the settings in step 6 instead of the first three lines here.

~~~powershell
$env:APP_MODE='local'
$env:AGENT_RUNTIME='deterministic'
$env:APP_DATA='\\?\' + (Join-Path $PWD.Path '.runtime\offline')
.\.venv\Scripts\python.exe -m app.cli list
$project = Read-Host 'Paste the project ID'
.\.venv\Scripts\python.exe -m app.cli status $project
~~~

Choose the command for your goal. Stop any previous viewer using the same port first.

**Continue a saved review or interrupted run**

~~~powershell
.\.venv\Scripts\python.exe -m app.cli resume $project --interactive --port 8031 --timeout 14400
~~~

**View a saved draft** using its revision number from the status output.

~~~powershell
$revision = [int](Read-Host 'Enter the draft revision number')
.\.venv\Scripts\python.exe -m app.cli serve $project --draft $revision --port 8031
~~~

**View the latest published release**

~~~powershell
.\.venv\Scripts\python.exe -m app.cli serve $project --port 8031
~~~

Both viewers use [port 8031](http://127.0.0.1:8031/). Stop the viewer with **Ctrl+C** before entering another command in that terminal.

**Export a draft ZIP** to the current directory. Choose a new filename if the file already exists. The ZIP contains source excerpts, so restrict access like the original source.

~~~powershell
$revision = [int](Read-Host 'Enter the draft revision number')
.\.venv\Scripts\python.exe -m app.cli export $project "draft-$project-v$revision.zip" --draft $revision
~~~

## 6. Optional Azure OpenAI run

Use this mode for A1 Program Analyst, A2 Data & Integration and A3 Documentation. All three use `gpt-5-mini`. Obtain the configured model endpoint and inference access from your Azure administrator. Live requests may incur charges. Use only source approved for Azure processing.

Create the local settings file if absent, preserving any existing settings.

~~~powershell
if (!(Test-Path .\config\.env)) {
    Copy-Item .\config\.env.example .\config\.env
}
notepad .\config\.env
~~~

Fill in `AZURE_OPENAI_ENDPOINT` with the model endpoint. Keep `AZURE_OPENAI_DEPLOYMENT=gpt-5-mini`. Save and close the file. Keep credentials out of Git and shared terminal logs.

For Azure CLI authentication, install the CLI if needed with `winget install --id Microsoft.AzureCLI -e`, restart the terminal and return to the project folder. Then sign in with an account that can use the deployment. Skip sign-in if your team already supplies `AZURE_OPENAI_API_KEY` securely in the environment.

~~~powershell
az login
~~~

Configure local storage with direct inference. The access check makes a live call for each role.

~~~powershell
$env:APP_MODE='local'
$env:AGENT_RUNTIME='direct'
$env:APP_DATA='\\?\' + (Join-Path $PWD.Path '.runtime\direct')
.\.venv\Scripts\python.exe -m app.cli check-model
~~~

After the check succeeds, start a new project and follow step 4.

~~~powershell
.\.venv\Scripts\python.exe -m app.cli run AS400_CLMAPP_Synthetic_Source.zip --name CLMAPP-Azure --interactive --port 8031 --timeout 14400
~~~

## 7. Use your own source

Choose the first three environment settings from step 3 or 6. Replace the example path with an approved ZIP or exported source folder. Quotes support paths with spaces.

~~~powershell
$source = 'C:\Exports\My Application.zip'
if (Test-Path -LiteralPath $source) {
    .\.venv\Scripts\python.exe -m app.cli run $source --name 'My Application' --interactive --port 8031 --timeout 14400
} else {
    Write-Warning 'Check the source path and try again.'
}
~~~

## Troubleshooting

| Symptom | What to check |
| --- | --- |
| Python cannot find `app` or `requirements.txt` | Return to step 1 and verify both paths. |
| Missing Python package | Repeat the pip command from step 2 with the same environment. |
| Discovery fails with `FileNotFoundError` | Check the extended `APP_DATA` path in step 3. If a failed project is in the same directory, resume it and choose `retry` when offered. |
| Port in use | Stop the old viewer or replace 8031 in the command and browser URL with a free port such as 8032. |
| Browser cannot connect | Wait for the review prompt and check that the terminal is still running the viewer. |
| Project missing | Check `APP_DATA` and run `list`. The README's revision 81 requires its original saved data. A fresh checkout can generate its own draft with step 3. |
| Azure access check fails | Verify endpoint, credential, deployment and inference permissions. See [Azure setup](docs/azure.md). |

If Doxygen or Graphviz is outside PATH, adjust these paths to match your installation and run them before generating documentation in each new terminal.

~~~powershell
$env:DOXYGEN_PATH = 'C:\Program Files\doxygen\bin\doxygen.exe'
$env:GRAPHVIZ_DOT = 'C:\Program Files\Graphviz\bin\dot.exe'
& $env:DOXYGEN_PATH --version
& $env:GRAPHVIZ_DOT -V
~~~

For more options, run `.\.venv\Scripts\python.exe -m app.cli run --help` or see the [README](README.md).
