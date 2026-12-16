# studio3t-ui

Controls the windows of a running **Studio 3T** desktop app from the command
line, and nothing else. After each step it reports what Studio 3T wrote to its
log, and it can save screenshots. Made for reproducing bugs and collecting the
evidence, by hand, from a script or with an AI assistant that can run commands.

## Requirements

- Windows
- Python 3.9+, no third-party dependencies
- One running Studio 3T

By default it only accepts a Studio 3T that runs as `java.exe` or `javaw.exe`
(started from source). For an installed app, give its process name, for example
`--exe "Studio 3T.exe"`. Check the name in Task Manager. This was tested only
with an app started from source.

## Usage

```bash
# Look, without touching anything
python studio3t_ui.py windows
python studio3t_ui.py snapshot
python studio3t_ui.py screenshot --out window.png

# Act
python studio3t_ui.py click --name "IntelliShell"
python studio3t_ui.py click -x 800 -y 600
python studio3t_ui.py type --text "hello"
python studio3t_ui.py key enter
python studio3t_ui.py scroll -x 800 -y 600 --ticks -3
```

`snapshot` lists the named controls with their positions. `-x` and `-y` are
pixels in the screenshot of the same window. Dialogs and popups are separate
windows: take the handle from `windows` and pass it with `--window`.
`python studio3t_ui.py click --help` lists every option.

## Log changes of a step

`click`, `type`, `key` and `scroll` print a summary of what was logged during
the step: the number of entries per level, the first line of each warning and
error, and, if your log contains the AI Helper traffic, its tool calls, their
results and the answer.

```
key enter
log: 20 DEBUG, 1 ERROR, 36 INFO
log problems:
  ERROR 10:15:27 ToolService.run: Tool execution failed: find_documents: ...
AI Helper:
  10:15:27 AI calls find_documents {"connectionId":"My connection","database":"shop",...}
  10:15:27 find_documents returned: Error: Invalid connectionId format: My connection
  10:15:31 AI answers: ...
```

| Option | Meaning |
|---|---|
| `--settle 1` | the step ends after this many seconds without new log text |
| `--timeout 15` | longest wait, in seconds |
| `--wait-for REGEX` | wait until this text appears in the log |
| `--wait-answer` | wait until the AI Helper has answered; use a longer `--timeout` |
| `--log PATH` | the log file; default is the `~/.3T*/log.txt` written last |
| `--no-log` | no log report |

Only text logged between the start and the end of the step is reported, and it
can include background work that the step did not cause. How much there is
depends on the log level Studio 3T was started with.

## Screenshots

Add `--shots DIR` to a step to save numbered evidence: a picture of each larger
Studio 3T window and the full log text of the step.

```bash
python studio3t_ui.py key enter --shots shots/my-bug --wait-answer --timeout 90
# shots/my-bug/001-key.log
# shots/my-bug/001-key-1.png
```

## Safety

- Input is refused unless Studio 3T is the active window and the target point
  belongs to it. Leave the mouse and keyboard alone during a run.
- Typing into a field that Windows reports as a password field is refused.
- Clicking a control named like Delete, Drop or Remove needs `--force`. This
  relies on the control's name, so it **does not catch buttons without a name**,
  and it does not cover `key enter` on a focused button. Use a test connection,
  not production.
- Every action is written to `studio3t-ui.log` next to the script. Typed text is
  not written there, only its length.

**Check screenshots and logs before you share them.** They can contain host
names, user names, queries and documents. Common forms of passwords, tokens and
API keys are replaced by `<hidden>` in the log output, but this is pattern
matching and can miss some. Screenshots are not masked at all.

If an AI assistant runs this script, whatever it reads from the output and the
screenshots goes to that assistant's provider.
