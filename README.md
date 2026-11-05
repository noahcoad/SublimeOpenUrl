# Open URL

Open files, folders, web URLs, and search queries from anywhere in Sublime Text — and a lot more besides.

- **Open URL** — the original: open the file/folder/URL under the cursor.
- **Select URL** — expand the cursor to a URL/path region and copy it to the clipboard.
- **Copy Deep Link** — copy a `path:line:/regex/` link pointing at the cursor.
- **Copy Transformed Path** — copy the current file path through a user-supplied shell transform (clipboard normalizers, anonymizers, etc.).
- **Paste Relative Path** — paste a clipboard path as the shortest of relative / `~/...` / absolute, with markdown backtick wrapping.
- **System Open this File** — hand the path under the cursor, or else the file you're editing, to the OS default opener.

## Install

Look for **Open URL** in [Package Control](http://wbond.net/sublime_packages/package_control).

## Quick start

Put the cursor inside a file path, folder path, URL, or word and run **Open URL**:

- <kbd>ctrl+u</kbd> on macOS
- <kbd>ctrl+alt+u</kbd> on Linux/Windows
- right-click → **Open URL**
- <kbd>alt</kbd> + double-click
- <kbd>shift+cmd+p</kbd> → **Open URL**

Try it on these:

```
$HOME/Desktop
https://news.ycombinator.com
google.com
search_for_me
```

## How **Open URL** resolves what you select

### Paths with spaces

Put the cursor anywhere inside a path wrapped in **any** matched delimiter pair and the whole path is selected, spaces and all. All seven pairs behave identically:

```
'~/OneDrive/Q CST - ALL/Customers/3M'
"~/OneDrive/Q CST - ALL/Customers/3M"
`~/OneDrive/Q CST - ALL/Customers/3M`
(~/OneDrive/Q CST - ALL/Customers/3M)
[~/OneDrive/Q CST - ALL/Customers/3M]
{~/OneDrive/Q CST - ALL/Customers/3M}
<~/OneDrive/Q CST - ALL/Customers/3M>
```

Details:

- The wrapper is stripped before resolution, so the path itself is what gets opened.
- A deep-link suffix after the closing delimiter stays attached — `[my file.py]:42` opens `my file.py` at line 42.
- When pairs nest, the innermost one wins: in `<a href='~/a b.txt'>` the cursor selects `~/a b.txt`.
- A pair that opens *and* closes before the cursor isn't treated as a wrapper, so a Markdown checkbox (`- [ ] visit google.com`) still resolves `google.com` normally.
- `${VAR}` braces are part of the path, never a delimiter pair — `${HOME}/Desktop` selects whole.
- Backslash-escaped spaces (`~/a\ b.txt`) also work, unwrapped.

#### Wrapped path *plus* prose

When the quotes wrap a path **and** a comment, the whole thing isn't a path — so the wrapper is ignored and the token under the cursor is used instead:

```
  - "~/txt/aws/qcst/prj_wbr_weekly_customer_project_status.txt — project notes / reference for this prompt"
```

Cursor anywhere in the path opens the file; a `:42` deep-link suffix on it still works. This only kicks in when the wrapped text doesn't resolve *and* the bare token does resolve — on disk, or as a URL with an explicit scheme — so a genuine spaced path (`"~/Q CST - ALL/3M"`) still selects whole. Put the cursor in the prose half instead and you get the whole quoted string (which then falls through to a web search).

### Markdown links

The cursor can sit **anywhere** inside an inline markdown link — on either bracket, inside the label, on the paren, or in the target — and Open URL resolves the *target*:

```
[bits - OneDrive](https://amazon-my.sharepoint.com/shared?id=%2Fsites%2FQCST)
[my notes](~/txt/Q CST - ALL/notes.txt)
[docs](<~/txt/a b.txt>)
[wiki](https://en.wikipedia.org/wiki/Rust_(programming_language))
[foo](~/txt/f.py:12:/^def foo/)
```

Details:

- Targets may contain spaces, with or without an angle wrapper — the whole target is taken.
- A `"title"` after the target is dropped, as are surrounding whitespace and the `<...>` wrapper.
- Parens nest one level, so `Rust_(programming_language)` survives; a deep-link suffix in the target still works.
- A link with an empty target (`[a]()`) falls back to normal expansion, so the label is what resolves.
- Reference-style links (`[a][b]`) aren't followed — only inline `[label](target)`.

### In-page anchors (`#heading`)

A target that's a bare `#slug` — a table-of-contents entry pointing at a heading in the same file — jumps the cursor to that heading and centers it:

```
4. [Quick Product Guidance Needs](#quick-product-guidance-needs)
```

Details:

- Slugs follow GitHub's rules: lowercased, inline markdown unwrapped, punctuation dropped, spaces to hyphens. `## Q&A: What's Next?` → `#qa-whats-next`.
- Repeated headings take GitHub's `-1` / `-2` suffixes, so `#overview-1` lands on the second `## Overview`.
- An explicit `{#custom-id}` on the heading wins over the derived slug.
- Headings inside fenced code blocks are ignored.
- When no heading matches, the token falls through to the normal cascade — so a plain `#hashtag` in prose still web-searches as before.

### Cursor at the start of a line, or on a bullet

With nothing under the cursor worth opening, Open URL scans rightward and takes the first thing on the line — a markdown link if there is one, otherwise the first resolvable token:

```
1. [Leader's Priorities](#leaders-priorities)
    - [Leader's Priorities](#leaders-priorities)
- [my notes](~/txt/a b.txt)
Dream Analysis, https://claude.ai/chat/381fa171
```

Details:

- "Start of a line" includes a cursor sitting in the leading indent, on a `-` / `*` / `+` bullet, on a `1.` / `1)` number, or after a `>` blockquote mark — anywhere in the item's lead-in.
- A markdown link wins over the token walk, since its target is explicit and often unwalkable: a label with spaces or an in-page `#anchor` splits into tokens that resolve as nothing.
- The scan only kicks in when the token actually under the cursor doesn't resolve, so a bullet whose marker is itself a path (rare, but) is untouched.
- A `- [ ] todo` checkbox isn't a link (no parens), so `- [ ] visit google.com` still opens `google.com`.

### URLs with a scheme

A `scheme://...` URL is matched as one unit from any cursor position inside it, so a **comma in a query string no longer truncates it**:

```
https://www.google.com/search?q=one,two
```

(A comma is otherwise a delimiter, which is what splits `notes.txt,other.txt` into two paths — that still works.)

Details:

- Trailing sentence punctuation (`.,;:!?`) is trimmed, so `see https://example.com.` opens without the period.
- Parens are kept when balanced (`Foo_(bar)`) and dropped when they're a wrapper (`(https://example.com)`).
- A quote, angle, square, or curly wrapper is never part of the URL.
- Two URLs on one line are separate spans; the one under the cursor wins.

### Resolution order

After expanding the selection (using `delimiters`), Open URL tries the following in order. The first match wins.

1. **File** — opens it in Sublime, or shows a menu (edit / reveal / new window / system open).
2. **Folder** — shows a menu (new window / reveal / add to project).
3. **Web URL** (e.g. `google.com` or `https://example.com`) — opens in your browser.
4. **`other_custom_commands` match** — passes the text to whatever shell command you've configured.
5. **Fallback** — show the modify-or-search panel, populated from `web_searchers`.

In source code, a comment marker glued to a path is left out — `#~/notes.txt` opens `~/notes.txt`, `//src/app.js` opens `src/app.js` — because the marker's syntax scope matches `scope_stop`. If the full token is a path that exists (`//etc/hosts`), it wins.

A `KEY=path` token narrows to the side of the `=` under the cursor when only that side is a real path, so `alias netlog=~/code/script/netlog` and `--config=~/app.toml` open the path. A token that resolves whole, or a URL query string (`coad.net/x?a=b`), is left alone.

Paths can be **absolute**, **relative to the current file**, or **relative to the project root**. Env vars and `~` are expanded. The selection can be tweaked further with [URL/Path Transforms](#url--path-transforms).

Every one of those menus names its target on the panel's input line, so you can see **which** candidate the transforms actually resolved to before you pick an action — `📄` for a file (with any deep-link suffix, e.g. `📄 ~/txt/notes.md:42`), `📁` for a folder, `◆` for an `other_custom_commands` match, `🔍` for the fallback panel. Home is shown as `~`. The hint sits in the filter field, so it clears as soon as you type to narrow the list.

## Commands

| Command | macOS | Linux/Windows |
|---|---|---|
| **Open URL** | <kbd>ctrl+u</kbd> · <kbd>alt</kbd>+double-click | <kbd>ctrl+alt+u</kbd> · <kbd>alt</kbd>+double-click |
| **Open URL: Select URL** | <kbd>ctrl+shift+u</kbd> | <kbd>ctrl+alt+shift+u</kbd> |
| **Open URL: Copy Deep Link** | <kbd>ctrl+alt+shift+u</kbd> | <kbd>ctrl+alt+shift+d</kbd> |
| **Open URL: Copy Transformed Path** | <kbd>ctrl+alt+shift+c</kbd> | <kbd>ctrl+alt+shift+c</kbd> |
| **Open URL: Paste Relative Path** | <kbd>ctrl+alt+v</kbd> | <kbd>ctrl+alt+v</kbd> |
| **Open URL: System Open this File** | <kbd>ctrl+alt+o</kbd> | <kbd>ctrl+alt+shift+o</kbd> |
| **Open URL: Skip Menu** | (palette only) | — |
| **Open URL: Use Input** | (palette only) | — |

All default keybindings can be silenced by setting `open_url.disable_default_key_bindings: true` in your User `Preferences.sublime-settings`.

### Open URL: Skip Menu

Looks for **Open URL: Skip Menu** in the Command Palette, or bind it directly:

```json
{ "keys": ["your+key+binding"], "command": "open_url", "args": { "show_menu": false } }
```

This opens files for editing, or reveals folders, without showing the action menu.

### Open URL: Use Input

Prompts for a path or URL, then runs Open URL on whatever you type. Handy when nothing's selected and you want to navigate by name.

The panel is prefilled (and preselected, so typing replaces it) with the clipboard when the clipboard looks like a path or URL — anything that resolves on disk, including a deep link like `~/txt/notes.md:85` or a path with spaces, plus single tokens that merely look path-ish (`~/…`, `./…`, `/…`, `C:\…`, `://`, a bare domain) so you can edit a path that doesn't exist yet. A `file://` URI is converted to a plain path, and a surrounding quote/bracket pair is stripped. Prose, multi-line, and oversized clipboards leave the panel empty.

## Deep Links

Open URL recognizes "deep link" suffixes attached to a path with a colon, so you can jump to a specific spot inside a file. All forms work both ways: **Open URL** navigates to them, and **Open URL: Copy Deep Link** generates them for the cursor or selection.

| Suffix form | Example | What it does |
|---|---|---|
| `:LINE` | `notes.md:42` | Open `notes.md` at line 42. |
| `:START-END` | `notes.md:120-180` | Open `notes.md` and select lines 120–180 (inclusive). |
| `:"text"` | `notes.md:"hello world"` | Open `notes.md`; jump to the first case-insensitive match of `hello world`. |
| `:/regex/` | `notes.md:/^\s*http/` | Open `notes.md`; jump to the first match of the regex. |
| `:LINE:"text"` | `notes.md:11:"hello"` | Like `:"text"`, but among multiple matches prefer the one nearest line 11. If nothing matches, fall back to line 11. |
| `:LINE:/regex/` | `notes.md:11:/^\s*http/` | Same idea with regex. Robust to file edits — the line anchors the location even when the regex is loose or the line moved. |

A path of `.` means **the file you're in**: `.:42`, `.:"hello"`, `.:11:/^\s*http/` all navigate within the current view. A bare `.` with no suffix is still the folder. **Paste Relative Path** writes this short form for you — see [Pasting deep links](#pasting-deep-links).

The combined `:LINE:/regex/` form is what **Copy Deep Link** generates by default. The line number anchors the navigation; the regex (or quoted text) is a hint that improves precision when lines have shifted.

In generated regexes, words are joined by a literal space for readability. Leading indentation becomes `^\s*` (so re-indenting the line doesn't break the anchor), and a gap that isn't a single plain space — a tab, or a run of spaces — becomes `\s+`.

### Copy Deep Link output

| Cursor / selection state | Copies |
|---|---|
| Empty cursor on a blank line | `path:LINE` |
| Empty cursor on a non-blank line | `path:LINE:/^line prefix/` |
| Text selected | `path:LINE:"selected text"` |

How much of the line the anchor covers is yours to set. `deep_link_anchor_unit` is either `"words"` (whole whitespace-separated words — the default, 5 of them) or `"chars"` (a straight character count, which may cut mid-word), and `deep_link_anchor_length` is how many. A length that's missing or not a positive integer falls back to 5 for `words` and 40 for `chars`.

```json
// 20 characters instead of 5 words
"deep_link_anchor_unit": "chars",
"deep_link_anchor_length": 20,
```

A raw character cut often ends mid-word (`# 2026-10-06 Tues On`). Add `deep_link_anchor_min_length` and `chars` mode backs off to the last word boundary that fits within the length — unless that leaves fewer than the min, in which case it cuts at the length as before (a long URL, say). It's ignored in `words` mode, and a min that isn't a positive integer below the length turns snapping off.

```json
// up to 13 characters, ending on a whole word, but never fewer than 7
"deep_link_anchor_unit": "chars",
"deep_link_anchor_length": 13,
"deep_link_anchor_min_length": 7,
```

Shorter anchors are terser but match more loosely (the line-number hint breaks the tie); longer ones are near-unique but noisier to read and more fragile if you later reword the line.

Set `deep_link_line_number_only: true` in your settings to drop the regex/search part and emit (and parse) line-number-only deep links — useful if you find loose regex anchors more annoying than helpful.

### Pasting deep links

**Open URL: Paste Relative Path** preserves the suffix when pasting a clipboard path. So if your clipboard contains `/abs/path/notes.md:11:/^foo/`, pasting from a file in the same project yields `../notes.md:11:/^foo/` (with the suffix intact).

Paste it back into `notes.md` itself and the path drops out: `.:11:/^foo/`. Turn that off with `paste_same_file_dot_link: false`.

## Multiple cursors and multi-line selections

Open URL works with multiple cursors — every cursor is processed in parallel and the menu is skipped (treated like **Skip Menu**).

It also works with a single selection that spans multiple non-empty lines: each non-empty line is opened independently. So selecting

```
https://example.com/a
https://example.com/b
~/notes.md:42
```

and running **Open URL** opens all three.

## Custom commands

Open URL has three settings that drive the action menus:

- **`file_custom_commands`** — actions when the resolved path is a file.
- **`folder_custom_commands`** — actions when the resolved path is a folder.
- **`other_custom_commands`** — actions for text that's neither a file/folder nor a web URL.

Each entry is an object with these fields:

| Field | Required | Notes |
|---|---|---|
| `label` | yes | Shown in the quick panel. |
| `commands` | yes | Either a string (run via `shell=True`), an array (argv), or a reserved built-in name (see below). The path is appended unless the string/array contains `$url`, in which case `$url` is substituted. |
| `os` | no | `"osx"` / `"windows"` / `"linux"`. Entry only shows on this OS. |
| `pattern` | no | Regex matched against the path. Entry only shows when it matches. |
| `kwargs` | no | Passed through to [`subprocess.Popen`](https://docs.python.org/3.5/library/subprocess.html#popen-constructor). Two magic `cwd` values are supported: `"project_root"` and `"current_file"`. |
| `terminal` | no | Wrap the command in a terminal window (xterm on macOS/Linux, `cmd.exe` on Windows). |
| `pause` | no | Append a "press ENTER" prompt after the command exits. Pairs with `terminal`. |
| `pre_command` | no | String prepended to the command (e.g. `"sh"` for `"sh script.sh"`). |

Example: copy a file's path to the clipboard.

```json
"file_custom_commands": [
  { "label": "copy path", "commands": "printf '$url' | pbcopy" }
]
```

Example: open a folder in iTerm.

```json
"folder_custom_commands": [
  { "label": "open in iTerm", "os": "osx", "commands": ["open", "-a", "iTerm"] }
]
```

Example: run a shell script in a paused terminal window.

```json
"file_custom_commands": [
  {
    "label": "run",
    "pattern": "\\.sh$",
    "commands": ["sh"],
    "terminal": true,
    "pause": true
  }
]
```

### Built-in command sentinels

Sometimes the right action is in-process (no subprocess). Use one of these reserved strings for `commands`:

| Sentinel | What it does |
|---|---|
| `"edit_in_sublime"` | Open the file in Sublime. Honors any deep-link suffix on the path. |
| `"open_in_new_window"` | Open the path in a new Sublime window using the running ST instance. (On macOS this dispatches via the bundled `subl` binary so project events fire reliably for plugins like AutoOpenNotes.) |
| `"system_open"` | Hand off to the OS — `open` on macOS, `xdg-open` on Linux, `cmd /c start` on Windows. |
| `"add_to_project"` | Append the folder to the current Sublime window's project. |

The shipped defaults use these for **edit** (synthesized at runtime), **reveal**, **new window**, **system open**, and **add to project**.

## `autoactions` — pre-select an action by file type

Sometimes you want certain extensions to open without showing the menu. The `autoactions` setting matches files by `endswith` or `pattern` and pre-selects an action label from your `*_custom_commands` lists, either firing it immediately or pre-highlighting it in the menu.

Each entry:

| Field | Notes |
|---|---|
| `label` | Matches the `label` of an entry in `file_custom_commands`/`folder_custom_commands`, or one of the built-in sentinels. |
| `action` | `"auto"` skips the menu and runs the action immediately. `"menu"` shows the menu but pre-highlights the label. |
| `endswith` | Array of extensions, e.g. `[".sh", ".bash"]`. |
| `pattern` | Alternative to `endswith`: a regex on the resolved path. If both are set, `pattern` wins. |
| `os` | Optional OS filter. |

Defaults shipped with Open URL:

```json
"autoactions": [
  { "os": "windows", "endswith": [".exe", ".com"], "label": "run",  "action": "auto" },
  { "os": "windows", "endswith": [".bat", ".cmd"], "label": "run",  "action": "menu" },
  { "endswith": [".sublime-project"],              "label": "edit", "action": "auto" },
  { "endswith": [".txt", ".md", ".log", ".config", ".sublime-settings"],
    "label": "edit", "action": "auto" }
]
```

So a `.md` link auto-edits, a `.sh` link shows the menu pre-highlighting "run", and `.exe` files on Windows just run.

## URL / Path Transforms

Open URL applies these transforms to the selection before checking the file system:

- `aliases` — `{}` — string substitutions, applied first. Example: `{ "@db": "src/db/models" }` lets you type `@db/users` and have it resolve to `src/db/models/users`.
- `search_paths` — `["src"]` — directories prepended to the path.
- `file_prefixes` — `[]` — prefixes added to the basename.
- `file_suffixes` — `[".js"]` — suffixes (extensions) appended to the basename.

One path is generated for each combination of `search_paths × file_prefixes × file_suffixes`. The first one that resolves to an existing file or folder wins.

So with the defaults, typing `users` resolves to (in order): `users`, `users.js`, `src/users`, `src/users.js`. First file or folder that exists is opened.

## Web search

If the selection isn't a file, folder, or URL, Open URL shows a panel of search engines, populated from the `web_searchers` setting. The first entry in the panel is always **modify path**, which lets you tweak the term and try resolving it again.

```json
"web_searchers": [
  { "label": "google search", "url": "http://google.com/search?q=", "encoding": "utf-8" },
  { "label": "github code",   "url": "https://github.com/search?type=code&q=" }
]
```

Set `web_searchers` to `[]` if you'd rather have no search engines (only the modify-path entry remains).

## Copy Transformed Path

If you set `copy_path_transform` to a shell command, **Open URL: Copy Transformed Path** pipes the current file's path through that command and copies the result. **Copy Deep Link** uses the same transform on the path portion.

`{path}` in the template is replaced with the shell-quoted file path; the command's stdout becomes the new path. If the command exits non-zero, Open URL shows the error in the status bar and doesn't touch the clipboard.

```json
"copy_path_transform": "/opt/homebrew/bin/python3 ~/scripts/shortpath.py {path}"
```

The **Copy Transformed Path** palette entry is hidden when `copy_path_transform` is unset, so it doesn't clutter the palette unless you've configured it.

### Wrapping copied paths

`copy_path_wrap_char` (default `` ` ``) is the copy-side mirror of `plain_text_path_wrap_char` — same rules, applied when the link is put on the clipboard rather than when it's pasted. So `~/notes.txt:42:/^first five words/` gets copied as `` `~/notes.txt:42:/^first five words/` ``, and lands as one re-selectable token wherever you paste it, not just via **Paste Relative Path**.

- A deep link (`:42`, `:"text"`, `:/regex/`) is always enclosed.
- A plain path (from **Copy Transformed Path**) is enclosed only when it contains a space or another char that would break token re-selection.
- If the wrap char already appears in the path, the next available quote (`"`, `'`, `` ` ``) is used.
- Set it to `""` to copy bare, as before.

**Paste Relative Path** strips one enclosing pair off the clipboard, so a wrapped link round-trips without doubling up.

## System Open this File

**Open URL: System Open this File** hands a path to the OS default opener — `open` on macOS, `xdg-open` on Linux, `cmd /c start` on Windows. It's the `system_open` menu action without the menu. With the cursor on a path that exists on disk (resolved the same way Open URL does: aliases, search paths, `path:LINE` deep links), that path is opened; anywhere else, the file you're editing is. Handy for previewing a markdown file, HTML page, image, or CSV in its registered app.

In an unsaved buffer with no path under the cursor, it does nothing.

## Paste Relative Path

**Open URL: Paste Relative Path** turns a clipboard path into the shortest of:

- a path relative to the currently open file (with symlinks resolved on both sides, so symlinks-into-Dropbox don't produce huge `../../../`-chains)
- a `~/...`-shortened absolute path
- the absolute path itself

Behavior:

- Web URLs (containing `://`) are pasted as-is.
- `file://...` URIs are stripped first.
- Deep-link suffixes (`:42`, `:/regex/`, etc.) are preserved.
- A deep link into the file you're pasting into becomes `.` plus the suffix (`.:42:/^foo/`), controlled by `paste_same_file_dot_link`. A bare path to the same file keeps its name.
- One enclosing pair of quotes or brackets around the clipboard text is stripped first, so a link copied with `copy_path_wrap_char` doesn't get double-wrapped.
- In Markdown views, the result is wrapped in backticks (controlled by `paste_relative_path_markdown_backticks`).
- In non-Markdown views (`.txt`, plain text, code), the result is wrapped in `` ` `` — the `plain_text_path_wrap_char` setting — when it contains chars that would break re-selection (spaces, apostrophes, brackets, angle brackets, commas) or carries a deep-link suffix, so the pasted link re-selects as one token. If that char already appears in the path, the next available quote (`"`, `'`, `` ` ``) is used. Set the setting to `""` to only wrap on re-selection-breaking chars, with `"` preferred.

## Settings reference

Open with **Preferences → Package Settings → Open URL → Settings**.

| Setting | Default | Purpose |
|---|---|---|
| `delimiters` | `" \t\n\r\"'`` `,*<>[](){}` ` | Selection-expansion terminators (Markdown-friendly defaults). Text wrapped in any matched pair — `""` `''` ` `` ` `()` `[]` `{}` `<>` — selects whole, so paths with spaces work. |
| `scope_stop` | `"punctuation.definition.comment"` | [Selector](https://www.sublimetext.com/docs/selectors.html) for scopes that also end the selection, so a comment marker glued to a path (`#~/notes.txt`, `//src/app.js`) is left out. If the marker turns out to be part of a path that exists (`//etc/hosts`), the full token is kept. `""` turns this off. |
| `trailing_delimiters` | `";.:"` | Recursively stripped from the end of the URL/path. |
| `web_browser` | `""` | Browser name (from [Python's `webbrowser` list](https://docs.python.org/3.3/library/webbrowser.html)). Empty = system default. |
| `web_browser_path` | `""` | Explicit browser executable path. Overrides `web_browser`. |
| `web_searchers` | `[google search]` | List of search engines shown in the modify-or-search panel. |
| `aliases` | `{}` | String substitutions applied to the selection. |
| `search_paths` | `["src"]` | Directory roots tried as prefixes. |
| `file_prefixes` | `[]` | Prefixes added to the basename. |
| `file_suffixes` | `[".js"]` | Extensions tried on bare names. |
| `file_custom_commands` | (6 entries) | Action menu for files. |
| `folder_custom_commands` | (6 entries) | Action menu for folders. |
| `other_custom_commands` | `[]` | Action menu for non-file/non-folder text. |
| `autoactions` | (4 entries) | Per-extension auto-action rules. |
| `deep_link_line_number_only` | `false` | When true, deep links are line numbers only (no `:"text"` or `:/regex/`). |
| `deep_link_anchor_unit` | `"words"` | Unit for the **Copy Deep Link** regex anchor: `"words"` or `"chars"`. |
| `deep_link_anchor_length` | `5` | How many words/chars of the line go in the anchor. Falls back to 5 (`words`) / 40 (`chars`) if invalid. |
| `deep_link_anchor_min_length` | unset | `chars` only: snap the cut back to a word boundary, but not below this many chars. Unset or invalid means a plain cut. |
| `copy_path_transform` | `""` | Shell command for transforming file paths in Copy Deep Link / Copy Transformed Path. |
| `paste_relative_path_markdown_backticks` | `true` | Wrap pasted paths in backticks in Markdown views. |
| `paste_same_file_dot_link` | `true` | **Paste Relative Path** writes a deep link into the current file as `.:42:/^foo/` instead of `notes.txt:42:/^foo/`. |
| `plain_text_path_wrap_char` | `` "`" `` | Char enclosing a pasted path in non-Markdown views when it has a space (or other re-selection breaker) or a deep-link suffix. `""` = old behavior (quote only on breaking chars). |
| `copy_path_wrap_char` | `` "`" `` | Char enclosing a path or deep link copied by **Copy Deep Link** / **Copy Transformed Path**. Deep links always; plain paths only on re-selection-breaking chars. `""` = copy bare. |

### Project-specific settings

Any of these settings can be overridden per project via the project file:

```json
{
  "folders": [{ "path": "." }],
  "settings": {
    "open_url": {
      "search_paths": ["src", "lib"],
      "file_suffixes": [".tsx", ".ts"]
    }
  }
}
```

Project settings completely replace user settings for the keys they specify (no array deep-merge).

### Disable default key bindings

Add `"open_url.disable_default_key_bindings": true` to your User `Preferences.sublime-settings`. All six Open URL key bindings and the <kbd>alt</kbd>+double-click mouse binding become inactive; rebind them yourself in your User `Default.sublime-keymap` if you like.

## Release notes

[See version history.](https://github.com/noahcoad/SublimeOpenUrl/tree/master/messages)

## Development

Tests run in plain Python (no Sublime Text instance required):

```sh
py tests/test_open_url.py
py -m pytest tests/test_open_url.py -q
```

They live in `tests/` rather than the package root because Sublime Text loads every top-level `.py` as a plugin, which made it log `reloading plugin open-url.test_open_url` on every change.

The test suite is the only check. Lint and type-check tooling (`isort`, `flake8`, `pyright`) and the `pre-push` hook that ran them were removed — see [docs/removed-dev-tooling.md](docs/removed-dev-tooling.md) to restore them.

If you use `pyenv`, [the `3.8` version](https://www.sublimetext.com/docs/api_environments.html) in `.python-version` won't match a real `pyenv` version directly. Install some `3.8.X` and symlink: `ln -s ~/.pyenv/versions/3.8.X ~/.pyenv/versions/3.8`.

## Credits

Author: [@noahcoad](http://twitter.com/noahcoad).

Inspired by [peterc's forum thread](http://www.sublimetext.com/forum/viewtopic.php?f=2&t=4243) and [KatsuomiK's gist](https://gist.github.com/3542836).

See also: [Open URL](https://packagecontrol.io/packages/Open%20URL) and [other](https://packagecontrol.io/browse/authors/noahcoad) Sublime packages.