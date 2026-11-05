"""Open URL — a Sublime Text plugin for opening files, folders, and URLs from anywhere in the editor.

Public commands (registered with Sublime Text):
	open_url               — open the file / folder / URL under the cursor
	select_url             — expand the cursor to a URL/path region and copy it to the clipboard
	copy_deep_link         — copy a ``path:LINE:/regex/`` link pointing at the cursor
	copy_transformed_path  — copy the current file path through ``copy_path_transform``
	paste_relative_path    — paste a clipboard path normalized to the shortest form
	system_open_this_file  — hand the path under the cursor (else the current file) to the OS opener

Module entry points:
	OpenUrlCommand.run / handle  — the resolution cascade (file -> folder -> web URL -> custom -> search)
	parse_file_location          — splits ``path:LINE`` / ``:"text"`` / ``:/regex/`` / ``:N-M`` deep links
	find_deep_link_span          — locates a deep-link token (spaces/quotes and all) under the cursor
	find_heading_slug_row        — resolves a markdown ``#anchor`` to the heading row it names
	ENCLOSING_PAIRS              — the matched delimiter pairs that let a spaced path select whole
	apply_path_transform         — runs the ``copy_path_transform`` shell command
	select_default_opener        — autoaction matcher for ``file_custom_commands`` / ``folder_custom_commands``

Settings live in ``open_url.sublime-settings`` (see README for the full list of keys). User-folder
settings replace defaults entry-by-entry; project ``["settings"]["open_url"]`` overrides both.

Sentinel command names (used in ``commands`` strings inside ``*_custom_commands``):
	edit_in_sublime, open_in_new_window, system_open, add_to_project
These dispatch in-process via ``_run_builtin`` rather than spawning a subprocess.

Repository: https://github.com/noahcoad/SublimeOpenUrl
"""

from __future__ import annotations

import os
import re
import shlex
import subprocess
import threading
import urllib.parse
import webbrowser
from typing import TypedDict, cast
from urllib.parse import quote, urlparse

import sublime  # type: ignore
import sublime_plugin  # type: ignore

from .lib.url import is_url

Settings = TypedDict(
	"Settings",
	{
		"delimiters": str,
		"scope_stop": str,
		"trailing_delimiters": str,
		"web_browser": str,
		"web_browser_path": list,
		"web_searchers": list,
		"file_prefixes": list,
		"file_suffixes": list,
		"search_paths": list,
		"aliases": dict,
		"file_custom_commands": list,
		"folder_custom_commands": list,
		"other_custom_commands": list,
		"deep_link_line_number_only": bool,
		"deep_link_anchor_unit": str,
		"deep_link_anchor_length": int,
		"deep_link_anchor_min_length": int,
		"copy_path_transform": str,
		"paste_relative_path_markdown_backticks": bool,
		"paste_same_file_dot_link": bool,
		"plain_text_path_wrap_char": str,
		"copy_path_wrap_char": str,
		"autoactions": list,
	},
)

# these are necessary to convert settings object to a dict, which can then be merged with project settings
settings_keys = [
	"delimiters",
	"scope_stop",
	"trailing_delimiters",
	"web_browser",
	"web_browser_path",
	"web_searchers",
	"file_prefixes",
	"file_suffixes",
	"search_paths",
	"aliases",
	"file_custom_commands",
	"folder_custom_commands",
	"other_custom_commands",
	"deep_link_line_number_only",
	"deep_link_anchor_unit",
	"deep_link_anchor_length",
	"deep_link_anchor_min_length",
	"copy_path_transform",
	"paste_relative_path_markdown_backticks",
	"paste_same_file_dot_link",
	"plain_text_path_wrap_char",
	"copy_path_wrap_char",
	"autoactions",
]

# Reserved built-in command names recognized when an opener's "commands" is a string.
# Users can write { "commands": "add_to_project" } etc. to invoke these in-process
# instead of spawning a subprocess.
BUILTIN_COMMANDS: frozenset[str] = frozenset(
	{
		"edit_in_sublime",
		"open_in_new_window",
		"system_open",
		"add_to_project",
	}
)


# Enclosing delimiter pairs. Text wrapped in any of these is treated as a single
# token by find_selection, so a path containing spaces selects whole. Symmetric
# pairs (quotes) can't nest and use a nearest-neighbor scan; bracket pairs are
# depth-matched. Single source of truth: TOKEN_TERMINATORS, _RESELECTION_BREAKERS,
# strip_enclosing_pair, and _DEEP_LINK_TOKEN_RE all derive from this.
ENCLOSING_PAIRS: tuple[tuple[str, str], ...] = (
	('"', '"'),
	("'", "'"),
	("`", "`"),
	("(", ")"),
	("[", "]"),
	("{", "}"),
	("<", ">"),
)

# Chars that end a bare (unwrapped) token during selection expansion.
#
# This is find_selection's set; the ``delimiters`` setting is get_selection's. They
# agree on every char except three, each deliberate: find_selection scans a single
# line so '\n'/'\r' can't occur, and '*' is excluded so a regex deep link like
# ``f.txt:/^\s*http/`` isn't split mid-pattern.
TOKEN_TERMINATORS: frozenset[str] = frozenset("\t ,") | frozenset(c for pair in ENCLOSING_PAIRS for c in pair)

# ``${VAR}`` is a path chunk, not a brace pair — its braces are never delimiters.
# Env var names hold no whitespace, so a brace group containing any is a real brace
# pair, not an expansion. Single source of truth, also embedded in _DEEP_LINK_TOKEN_RE.
_VAR_BRACE_SRC = r"\$\{[^{}\s]*\}"
_VAR_BRACE_RE = re.compile(_VAR_BRACE_SRC)


def _var_brace_indices(text: str) -> frozenset[int]:
	"""Indices of the ``{`` and ``}`` chars of every ``${VAR}`` expansion in ``text``."""
	out: set[int] = set()
	for m in _VAR_BRACE_RE.finditer(text):
		out.add(m.start() + 1)
		out.add(m.end() - 1)
	return frozenset(out)


# ``<!-- ... -->`` is a comment marker, not an angle-bracket pair — otherwise an
# HTML comment wrapping prose swallows any URL inside it as one spaced "token".
_COMMENT_MARKER_RE = re.compile(r"<!--|-->")


def _comment_marker_indices(text: str) -> frozenset[int]:
	"""Indices of the ``<`` / ``>`` chars of every ``<!--`` / ``-->`` marker in ``text``."""
	return frozenset(m.start() if m.group(0)[0] == "<" else m.end() - 1 for m in _COMMENT_MARKER_RE.finditer(text))


def strip_enclosing_pair(text: str) -> str:
	"""Strip one matched enclosing pair (quote or bracket) from around ``text``."""
	if len(text) >= 2:
		for open_ch, close_ch in ENCLOSING_PAIRS:
			if text[0] == open_ch and text[-1] == close_ch:
				return text[1:-1]
	return text


def _symmetric_span(text: str, col: int, ch: str) -> tuple[int, int] | None:
	"""Span of the nearest ``ch``-delimited pair in ``text`` surrounding ``col``."""
	i = text.rfind(ch, 0, col)
	if i == -1:
		return None
	j = text.find(ch, max(col, i + 1))
	return None if j == -1 else (i, j)


def _scan_for_unmatched(text: str, positions: range, nest_ch: str, want_ch: str, skip: frozenset[int]) -> int:
	"""First index in ``positions`` holding a ``want_ch`` not closed by a nested ``nest_ch``.

	Returns -1 if there is none. Indices in ``skip`` are ignored (``${VAR}`` braces).
	"""
	depth = 0
	for i in positions:
		if i in skip:
			continue
		if text[i] == nest_ch:
			depth += 1
		elif text[i] == want_ch:
			if depth == 0:
				return i
			depth -= 1
	return -1


def _bracket_span(text: str, col: int, open_ch: str, close_ch: str, skip: frozenset[int]) -> tuple[int, int] | None:
	"""Span of the innermost ``open_ch``/``close_ch`` pair in ``text`` containing ``col``.

	Depth-matched in both directions so a pair that opens *and* closes before the
	cursor (a markdown ``[ ]`` checkbox, say) isn't mistaken for an opener.
	"""
	start = _scan_for_unmatched(text, range(min(col, len(text)) - 1, -1, -1), close_ch, open_ch, skip)
	if start == -1:
		return None
	end = _scan_for_unmatched(text, range(col, len(text)), open_ch, close_ch, skip)
	return None if end == -1 else (start, end)


def _starts_loc_suffix(nxt: str, after: str) -> bool:
	"""True if ``':' + nxt`` begins a deep-link suffix (line number, ``"text"``, or ``/regex/``)."""
	return nxt.isdigit() or nxt == '"' or (nxt == "/" and after != "/")


def find_enclosing_span(line: str, col: int) -> tuple[int, int] | None:
	"""Span of the token delimited by the innermost enclosing pair around ``col``.

	Lets a path containing spaces select whole from any cursor position inside it.
	Returns the span *inside* the delimiters, or None when the cursor isn't within
	any pair. Exception: when a deep-link suffix follows the closing delimiter
	(``[my file.py]:42``), the wrapper is kept and the span runs through the
	suffix — ``parse_file_location`` strips the pair later.
	"""
	skip = _var_brace_indices(line) | _comment_marker_indices(line)
	spans = []
	for open_ch, close_ch in ENCLOSING_PAIRS:
		span = (
			_symmetric_span(line, col, open_ch)
			if open_ch == close_ch
			else _bracket_span(line, col, open_ch, close_ch, skip)
		)
		if span is not None:
			spans.append(span)
	if not spans:
		return None

	# innermost (shortest) pair wins, so `"a (b c) d"` grabs the parens, not the quotes
	start, close = min(spans, key=lambda sp: sp[1] - sp[0])
	after = close + 1
	if after + 1 < len(line) and line[after] == ":" and _starts_loc_suffix(
		line[after + 1], line[after + 2 : after + 3]
	):
		end = after + 1
		while end < len(line) and line[end] not in TOKEN_TERMINATORS:
			end += 1
		return (start, end)
	return (start + 1, close)


def prepend_scheme(s: str) -> str:
	"""Prepend ``http://`` to ``s`` if it has no URL scheme; return as-is otherwise."""
	o = urlparse(s)
	if not o.scheme:
		s = "http://" + s
	return s


# a token is "path-ish" if it has a URL scheme, or is home-relative (~/x, ~user/x),
# relative (./x, ../x), rooted (/x, \\server\x), or a windows drive path (C:/x)
_PATHISH_RE = re.compile(r"^(?:~[^/\\]*[/\\]|\.{1,2}[/\\]|[/\\]|[A-Za-z]:[/\\])|://")

# clipboard larger than this is never a path, so don't bother pulling it in
CLIPBOARD_PREFILL_MAX = 4096


def looks_like_path(text: str) -> bool:
	"""True if ``text`` is plausibly a path or URL, even if it doesn't exist on disk.

	Used to decide whether clipboard contents are worth prefilling into the input panel.
	"""
	text = text.strip()
	if not text or len(text.split()) > 1:
		return False
	return bool(_PATHISH_RE.search(text)) or is_url(text)


def remove_trailing_delimiters(url: str, trailing_delimiters: str) -> str:
	"""
	Removes any and all chars in trailing_delimiters from end of url.
	"""
	if not trailing_delimiters:
		return url
	while url:
		if url[-1] in trailing_delimiters:
			url = url[:-1]
		else:
			break
	return url


def strip_file_scheme(text: str) -> str:
	"""Strip a leading file:// URI scheme, returning a plain path.

	Handles file://~/x, file:///abs/path, file://localhost/abs/path, and
	URL-decodes percent-encoded characters in the result.
	"""
	if not text:
		return text
	if not text.lower().startswith("file://"):
		return text
	rest = text[7:]
	if rest.lower().startswith("localhost/"):
		rest = rest[len("localhost") :]
	if rest.startswith("//"):
		rest = rest[1:]
	try:
		rest = urllib.parse.unquote(rest)
	except Exception:
		pass
	return rest


# Path part of a deep link meaning "the file in this view": ``.:42``, ``.:/^foo/``.
# Only with a suffix; a bare ``.`` is still the folder.
SAME_FILE_PATH = "."


def split_path_and_loc_suffix(text: str, line_number_only: bool = False) -> tuple[str, str]:
	"""Split ``text`` into (path, full_loc_suffix).

	``full_loc_suffix`` is everything from the deep-link separator onward,
	including any combined ``:N:/regex/`` or ``:N:"text"`` form. Returns
	``(text, "")`` when no valid suffix is present.

	Used by callers that want to keep a deep-link suffix attached as an opaque
	string (e.g. paste-relative-path).
	"""
	if "://" in text:
		return (text, "")
	sep_idx = find_loc_sep(text, line_number_only=line_number_only)
	if sep_idx == -1:
		return (text, "")
	suffix = text[sep_idx:]
	path = text[:sep_idx]
	# combined form: path may itself end with :N where N is a line number
	if not line_number_only:
		inner_sep = find_loc_sep(path, line_number_only=True)
		if inner_sep != -1 and path[inner_sep + 1 :].isdigit():
			suffix = path[inner_sep:] + suffix
			path = path[:inner_sep]
	return (path, suffix)


def find_loc_sep(text: str, line_number_only: bool = False) -> int:
	"""Find the last ':' that starts a valid deep-link location suffix.

	Returns the index of the ':', or -1 if not found. The next char must be a
	digit (line number), or — unless line_number_only — '"' (search) or
	'/' not followed by another '/' (regex; avoids matching '://' in URLs).

	The whole remainder must be a *complete* suffix, not just start like one:
	digits form a bare line number or N-M range, and bracketed forms close at
	the very end. Otherwise a ':' inside a regex/search body would win the
	backward scan — e.g. ``f.py:1:/^def foo\\(x\\):/`` (line ends in a colon)
	or ``f.py:1:/^foo:42/``.
	"""
	for i in range(len(text) - 1, 0, -1):
		if text[i] != ":" or i + 1 >= len(text):
			continue
		suffix = text[i + 1 :]
		nxt = suffix[0]
		if nxt.isdigit():
			if suffix.isdigit() or _RANGE_RE.match(suffix):
				return i
			continue
		if line_number_only:
			continue
		if nxt == '"' and len(suffix) >= 2 and suffix.endswith('"'):
			return i
		if nxt == "/" and len(suffix) >= 2 and suffix.endswith("/") and suffix[1] != "/":
			return i
	return -1


# Inline markdown link ``[label](inner)``. Brackets in the label and parens in the
# target nest one level deep, so ``[[MASTER] deck.pptx](url)`` and a wiki URL like
# ``Rust_(language)`` stay whole. The target is carved out of ``inner`` below rather
# than in the pattern, since it may hold spaces (a path) or a ``"title"`` suffix.
_MD_LINK_RE = re.compile(r"\[[^\[\]]*(?:\[[^\[\]]*\][^\[\]]*)*\]\((?P<inner>[^()]*(?:\([^()]*\)[^()]*)*)\)")

# optional ``"title"`` after a markdown link target: ``[a](url "the title")``
_MD_TITLE_RE = re.compile(r"\s+\"[^\"]*\"\s*$")


def find_markdown_link_span(line: str, col: int) -> tuple[int, int] | None:
	"""Span of the *target* of an inline markdown link in ``line`` containing ``col``.

	Lets the cursor sit anywhere in ``[label](target)`` — on the brackets, inside the
	label, or in the target — and still resolve the target. Without this the
	enclosing-pair scan would grab the label text and treat it as a search term.
	A ``"title"``, surrounding whitespace, and an angle wrapper (``<my file.txt>``)
	are all trimmed off. Returns None when the link has no target (``[a]()``).
	"""
	for match in _MD_LINK_RE.finditer(line):
		if match.start() <= col <= match.end():
			return _md_link_target_span(match)
	return None


def find_next_markdown_link_span(line: str, col: int) -> tuple[int, int] | None:
	"""Span of the target of the first inline markdown link *starting at or after* ``col``.

	Powers the line-start scan: a cursor in the leading indent or bullet of a list item
	like ``1. [Leader's Priorities](#leaders-priorities)`` has nothing under it worth
	opening, so look rightward for the first link on the line. Links with an empty
	target are skipped rather than ending the search.
	"""
	for match in _MD_LINK_RE.finditer(line):
		if match.start() < col:
			continue
		span = _md_link_target_span(match)
		if span is not None:
			return span
	return None


def _md_link_target_span(match: "re.Match") -> tuple[int, int] | None:
	"""Span of the target inside an ``_MD_LINK_RE`` match, or None when the target is empty.

	Trims a trailing ``"title"``, surrounding whitespace, and an angle wrapper
	(``<my file.txt>``).
	"""
	inner = match.group("inner")
	title = _MD_TITLE_RE.search(inner)
	if title:
		inner = inner[: title.start()]
	target = inner.strip()
	if not target:
		return None
	start = match.start("inner") + len(inner) - len(inner.lstrip())
	end = start + len(target)
	if len(target) > 2 and target[0] == "<" and target[-1] == ">":
		return (start + 1, end - 1)
	return (start, end)


# Everything a cursor can sit in ahead of a list item's content: indent, blockquote
# marks, and an optional ``-``/``*``/``+`` bullet or ``1.``/``1)`` number.
_LIST_LEAD_IN_RE = re.compile(r"^[\s>]*(?:[-*+]|\d+[.)])?\s*$")


def is_list_lead_in(text: str) -> bool:
	"""True when ``text`` (everything left of the cursor on its line) is only lead-in.

	A cursor in a bullet's indent or on the marker itself has no token under it worth
	opening, so it's treated like a line-start cursor and triggers the rightward scan.
	"""
	return bool(_LIST_LEAD_IN_RE.match(text))


# An ATX heading, its trailing closing ``###`` marks, and the ``{#custom-id}`` explicit
# anchor GFM/Pandoc honor. The ``\s+`` after the hashes is what keeps a bare ``#hashtag``
# line out of the heading table.
_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
_EXPLICIT_ANCHOR_RE = re.compile(r"\{#([^}]+)\}\s*$")
_FENCE_RE = re.compile(r"^\s*(?:```|~~~)")


def heading_slug(text: str) -> str:
	"""GitHub-style anchor slug for heading ``text`` (already stripped of its ``#`` marks).

	Mirrors GFM: inline markdown is unwrapped, punctuation dropped, spaces collapsed to
	hyphens, everything lowercased. Duplicate slugs are numbered by the caller.
	"""
	s = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)  # [label](target) -> label
	s = re.sub(r"<[^>]+>", "", s)  # inline html
	s = s.replace("`", "").replace("*", "")  # code spans and emphasis markers
	s = _EXPLICIT_ANCHOR_RE.sub("", s).lower()
	s = re.sub(r"[^\w\s-]", "", s, flags=re.UNICODE)  # \w keeps '_', which GFM keeps too
	return re.sub(r"\s+", "-", s.strip())


def find_heading_slug_row(text: str, anchor: str) -> int | None:
	"""0-based row of the heading in ``text`` whose anchor matches ``anchor`` (``#slug``).

	Headings inside fenced code blocks are skipped, an explicit ``{#id}`` wins over the
	derived slug, and repeats of a slug take GitHub's ``-1``/``-2`` suffixes. Returns
	None when nothing matches, so the caller can fall back to its normal handling.
	"""
	want = anchor.lstrip("#").strip().lower()
	if not want: return None
	seen: dict[str, int] = {}
	in_fence = False
	for row, line in enumerate(text.split("\n")):
		if _FENCE_RE.match(line):
			in_fence = not in_fence
			continue
		if in_fence: continue
		match = _HEADING_RE.match(line)
		if not match: continue
		body = match.group(2)
		explicit = _EXPLICIT_ANCHOR_RE.search(body)
		if explicit:
			if explicit.group(1).strip().lower() == want: return row
			continue
		base = heading_slug(body)
		if not base: continue
		n = seen.get(base, 0)
		seen[base] = n + 1
		if (base if n == 0 else "%s-%d" % (base, n)) == want: return row
	return None


# A scheme URL, matched as a unit so a comma inside a query string doesn't end it.
# Body stops at whitespace and at the quote/angle/square/curly delimiters, so a
# wrapped URL still comes out bare; parens are allowed but balanced below, since
# they appear both inside URLs (wiki articles) and as a wrapper around them.
_SCHEME_URL_RE = re.compile(r"[a-zA-Z][a-zA-Z0-9+.\-]*://[^\s<>\"'`\[\]{}]+")

# Sentence punctuation that follows a URL far more often than it ends one.
_URL_TRAILING_TRIM = ".,;:!?"


def find_scheme_url_span(line: str, col: int) -> tuple[int, int] | None:
	"""Span of the ``scheme://`` URL in ``line`` containing ``col``, else None.

	Exists because ``,`` is a token terminator — it separates comma-joined path
	lists — yet is perfectly legal in a query string, so ``?q=one,two`` used to
	open ``?q=one`` (issue #61). Matching the URL as a unit fixes that from any
	cursor position in it, where a terminator-based walk can only look one way.
	"""
	for match in _SCHEME_URL_RE.finditer(line):
		start, end = match.span()
		text = match.group(0)
		# drop trailing sentence punctuation, then any ')' with no '(' to pair with
		while text:
			if text[-1] in _URL_TRAILING_TRIM:
				text = text[:-1]
			elif text[-1] == ")" and text.count(")") > text.count("("):
				text = text[:-1]
			else:
				break
		end = start + len(text)
		if start <= col <= end:
			return (start, end)
	return None


def find_deep_link_span(line: str, col: int) -> tuple[int, int] | None:
	"""Find a bracketed deep-link token in ``line`` whose span contains ``col``.

	Handles ``path:N:/regex/`` and ``path:N:"text"`` where the body may contain
	spaces and quote chars — neither the enclosing-quote branch nor the plain
	token walk in ``find_selection`` can span those. Returns ``(start, end)``
	character offsets, or None when the cursor isn't inside such a token.
	"""
	for match in _DEEP_LINK_TOKEN_RE.finditer(line):
		start, end = match.span()
		if start <= col <= end and "://" not in match.group(0):
			return (start, end)
	return None


# path (no whitespace) + optional :N + :/regex/ or :"text"; body may hold spaces/quotes.
# Body must be non-empty and not start with '/', so a URL's '://' can't match.
# The path part excludes every enclosing delimiter, except that a whole ``${VAR}``
# expansion counts as a path chunk. The lookbehind requires the token to start at a
# line/token boundary (i.e. right after an opening delim, comma, or whitespace).
_PATH_EXCLUDED = re.escape("".join(sorted(TOKEN_TERMINATORS - {"\t", " "})))
_OPENERS = re.escape("," + "".join(sorted({open_ch for open_ch, _ in ENCLOSING_PAIRS})))
_DEEP_LINK_TOKEN_RE = re.compile(
	r"(?<![^\s" + _OPENERS + r"])"
	r"(?:" + _VAR_BRACE_SRC + r"|[^\s" + _PATH_EXCLUDED + r"])+?"
	r"(?::\d+)?:(?:/(?!/)(?:[^/\\]|\\.)+/|\"(?:[^\"\\]|\\.)+\")"
)


def match_openers(openers: list[dict], url: str) -> list[dict]:
	"""Filter ``openers`` to those whose ``os`` and ``pattern`` (if present) match the current platform and ``url``."""
	ret: list[dict] = []
	platform = sublime.platform()
	for opener in openers:
		pattern: str | None = opener.get("pattern")
		o_s: str | None = opener.get("os")
		if pattern and not re.search(pattern, url):
			continue
		if o_s and not o_s.lower() == platform:
			continue
		ret.append(opener)
	return ret


def resolve_aliases(url: str, aliases: dict) -> str:
	"""Apply the ``aliases`` substitution dict to ``url`` (each key replaced by its value)."""
	for key, val in aliases.items():
		url = url.replace(key, val)
	return url


def generate_urls(
	url: str, search_paths: list[str], file_prefixes: list[str], file_suffixes: list[str], trailing_delimiters: str
):
	"""Expand ``url`` into the cross product of search_paths × file_prefixes × file_suffixes.

	Also tries the input both with and without trailing delimiter chars stripped.
	Resolution callers iterate this list and use the first existing file or folder.
	"""
	urls: list[str] = []

	bare_urls = [url]
	clean = remove_trailing_delimiters(url, trailing_delimiters)
	if clean != url:
		bare_urls.append(clean)

	for u in bare_urls:
		for path in [""] + search_paths:
			d, base = os.path.split(os.path.join(path, u))
			for prefix in [""] + file_prefixes:
				for suffix in [""] + file_suffixes:
					urls.append(os.path.join(d, prefix + base + suffix))
	return urls


def merge_settings(window, keys: list[str]) -> Settings:
	"""Load Open URL settings, then layer per-project overrides from ``window.project_data()`` on top."""
	settings_object = sublime.load_settings("open_url.sublime-settings")
	settings = cast(Settings, {k: settings_object.get(k) for k in keys})

	project = window.project_data()
	if project is None:
		return settings
	try:
		for k, v in project["settings"]["open_url"].items():
			settings[k] = v
		return settings
	except Exception:
		return settings


def select_default_opener(
	autoactions: list[dict],
	openers: list[dict],
	path: str,
	is_folder: bool = False,
) -> tuple[int | None, str]:
	"""Choose a default opener from autoactions matching ``path``.

	Returns (index_into_openers, mode):
	  mode == "auto"  — invoke this opener immediately, skip the menu
	  mode == "menu"  — show the menu, but pre-highlight this opener
	  mode == "none"  — no autoaction matched

	Each autoaction entry: { os?, pattern? | endswith?, label, action }
	- ``label`` matches an opener's ``label`` exactly (first match wins).
	- ``action`` must be "auto" or "menu". Anything else falls through.
	"""
	platform = sublime.platform()
	for entry in autoactions or []:
		entry_os = entry.get("os")
		if entry_os and entry_os.lower() != platform:
			continue
		pattern = entry.get("pattern")
		endswith = entry.get("endswith")
		if pattern:
			if not re.search(pattern, path):
				continue
		elif endswith:
			if not any(path.endswith(ext) for ext in endswith):
				continue
		else:
			continue  # no matcher -> skip
		label = entry.get("label")
		action = entry.get("action")
		if action not in ("auto", "menu"):
			continue
		for idx, opener in enumerate(openers):
			if opener.get("label") == label:
				return (idx, action)
	return (None, "none")


def _wrap_in_terminal(args, *, pause: bool) -> tuple[list, dict]:
	"""Wrap ``args`` (a list to be exec'd) in a terminal invocation with optional pause."""
	platform = sublime.platform()
	cmd_str = " ".join(shlex.quote(str(a)) for a in args)
	if pause:
		cmd_str += '; read -p "Press [ENTER] to continue..."' if platform != "windows" else " & pause"
	if platform == "osx":
		return (["/opt/X11/bin/xterm", "-e", cmd_str], {})
	if platform == "linux":
		return (["/usr/bin/xterm", "-e", cmd_str], {})
	if platform == "windows":
		return (["cmd.exe", "/c", cmd_str], {"shell": False})
	return (args, {})


def no_window(kwargs: dict | None = None) -> dict:
	"""Return ``kwargs`` plus the creationflags that keep a child process off screen on Windows.

	Windows gives every child process its own console window unless told otherwise, so a helper we
	only ever launch for its side effect flashes an empty black box on screen. ``CREATE_NO_WINDOW``
	suppresses it; it's been in subprocess since 3.7, so ST4's 3.8 always has it. A no-op on macOS
	and Linux, where a subprocess has no console of its own to hide -- and where the constant itself
	doesn't exist, hence the reference living inside the platform branch.

	Spelled ``subprocess.CREATE_NO_WINDOW`` rather than the raw 0x08000000 on purpose.
	st_package_reviewer's subprocess check accepts a ``**kwargs`` expansion at a call site only if
	the same FILE also mentions the constant by name, so the literal read as unhandled to the bot.
	"""
	kwargs = dict(kwargs or {})
	if sublime.platform() == "windows":
		kwargs["creationflags"] = kwargs.get("creationflags", 0) | subprocess.CREATE_NO_WINDOW
	return kwargs


def system_open(path: str) -> None:
	"""Hand ``path`` off to the OS default opener (``open`` / ``xdg-open`` / ``cmd /c start``)."""
	platform = sublime.platform()
	if platform == "osx":
		args = ["open", path]
	elif platform == "windows":
		args = ["cmd.exe", "/c", "start", "", path]
	else:
		args = ["xdg-open", path]
	# ``start`` hands off and exits, so its console is pure flash -- the opened app is its own process.
	threading.Thread(target=lambda: subprocess.Popen(args, **no_window())).start()


class OpenUrlCommand(sublime_plugin.TextCommand):
	config: Settings

	def run(
		self,
		edit=None,
		url: str | None = None,
		show_menu: bool = True,
		show_input: bool = False,
	) -> None:
		"""Entry point for the ``open_url`` command.

		Resolves the cursor / selection (or the explicit ``url`` kwarg) into a file,
		folder, web URL, or search query and dispatches to the appropriate action.
		``show_menu=False`` skips the file/folder action menu; ``show_input=True``
		prompts the user for a path before dispatching.
		"""
		self.config = merge_settings(self.view.window(), settings_keys)

		if show_input:

			def on_done(input_url: str):
				"""Continuation invoked once the user has finished typing in the input panel."""
				self.handle(input_url, show_menu)

			self.view.window().show_input_panel("Path:", self.clipboard_prefill(), on_done, None, None)
			return

		# Sublime Text has its own open_url command used for things like Help > Documentation
		# so if a url is passed, open it instead of getting text from the view
		if url is not None:
			urls = [url]
		else:
			sels = list(self.view.sel())
			# multi-cursor or multi-line selection: process each non-empty line separately
			multi_line = (
				len(sels) == 1
				and not sels[0].empty()
				and len([line for line in self.view.substr(sels[0]).splitlines() if line.strip()]) > 1
			)
			if multi_line:
				urls = [line.strip() for line in self.view.substr(sels[0]).splitlines() if line.strip()]
			elif len(sels) > 1:
				urls = [self.view.substr(self.find_selection(region)).strip() for region in sels]
			else:
				# Single empty cursor or single-line selection — apply line-start scan heuristic.
				# A cursor in a bullet's indent or on its marker counts as line-start too:
				# there's no token under it, so scan the item's content to its right.
				sel0 = sels[0]
				lead_in = self.view.substr(sublime.Region(self.view.line(sel0.begin()).begin(), sel0.begin()))
				cursor_at_line_start = sel0.empty() and (
					bool(self.view.classify(sel0.begin()) & sublime.CLASS_LINE_START) or is_list_lead_in(lead_in)
				)
				u = self.view.substr(self.find_selection(sel0)).strip()
				if cursor_at_line_start and not self._is_resolvable(u):
					scanned = self._scan_line_for_url(sel0.begin())
					if scanned:
						u = scanned
				if not u:
					sublime.message_dialog("Nothing selected to open. Select or place cursor over text, link, or file then run command again.")
					return
				urls = [u]

		if len(urls) > 1:
			show_menu = False
		for url in urls:
			# strip an enclosing delimiter pair if the entire selection is wrapped
			url = strip_enclosing_pair(url)
			# un-escape backslash-escaped spaces (so "hello\ world.txt" -> "hello world.txt")
			url = url.replace("\\ ", " ")
			url = strip_file_scheme(url)
			url = os.path.expandvars(url)
			self.handle(url, show_menu)

	def handle(self, url: str, show_menu: bool) -> None:
		"""Apply transforms to ``url`` and dispatch: file action, folder action, web URL, custom command, or search."""
		# A bare ``#slug`` is a markdown in-page anchor — the target of a TOC entry like
		# ``4. [Quick Product Guidance Needs](#quick-product-guidance-needs)`` — so jump to
		# that heading in this view. Only when a heading actually matches, leaving a plain
		# ``#hashtag`` to fall through to the usual cascade.
		if url.startswith("#") and self.goto_heading_anchor(url):
			return
		url = resolve_aliases(url, self.config["aliases"])
		urls = generate_urls(
			url,
			self.config["search_paths"],
			self.config["file_prefixes"],
			self.config["file_suffixes"],
			self.config["trailing_delimiters"],
		)

		line_only = self.config.get("deep_link_line_number_only", False)
		for u in urls:
			# try as a real path first
			path = self.abs_path(u)
			if os.path.isfile(path):
				self.file_action(path, show_menu, u, location=None)
				return
			if self.view.file_name() and not u:
				# open current file if url is empty
				self.file_action(self.view.file_name(), show_menu, self.view.file_name(), location=None)
				return
			if os.path.isdir(path):
				self.folder_action(path, show_menu, u)
				return

			# then try splitting off a deep-link location and resolving the path part
			path_part, location = parse_file_location(u, line_number_only=line_only)
			if location is not None:
				if path_part == SAME_FILE_PATH and self.view.file_name():
					self.file_action(self.view.file_name(), show_menu, self.view.file_name(), location=location)
					return
				resolved = self.abs_path(path_part)
				if os.path.isfile(resolved):
					self.file_action(resolved, show_menu, path_part, location=location)
					return

		clean_path = remove_trailing_delimiters(url, self.config["trailing_delimiters"])
		if is_url(clean_path) or clean_path.startswith("http://") or clean_path.startswith("https://"):
			self.open_tab(prepend_scheme(clean_path))
			return

		openers = match_openers(self.config["other_custom_commands"], clean_path)
		if openers:
			self.other_action(clean_path, openers, show_menu)
			return

		self.modify_or_search_action(url)

	def cursor_path(self) -> str | None:
		"""Existing file or folder named by the token under the first cursor, else None.

		Runs the same token expansion and path cascade as ``handle`` (aliases, search
		paths, prefixes/suffixes, deep-link suffixes) but only returns on-disk hits.
		"""
		self.config = merge_settings(self.view.window(), settings_keys)
		sel0 = self.view.sel()[0]
		u = self.view.substr(self.find_selection(sel0)).strip()
		lead_in = self.view.substr(sublime.Region(self.view.line(sel0.begin()).begin(), sel0.begin()))
		at_line_start = sel0.empty() and (bool(self.view.classify(sel0.begin()) & sublime.CLASS_LINE_START) or is_list_lead_in(lead_in))
		if at_line_start and not self._is_resolvable(u): u = self._scan_line_for_url(sel0.begin()) or u
		if not u: return None
		url = os.path.expandvars(strip_file_scheme(strip_enclosing_pair(u).replace("\\ ", " ")))
		url = resolve_aliases(url, self.config["aliases"])
		urls = generate_urls(url, self.config["search_paths"], self.config["file_prefixes"], self.config["file_suffixes"], self.config["trailing_delimiters"])
		line_only = self.config.get("deep_link_line_number_only", False)
		for c in urls:
			if not c: continue
			path = self.abs_path(c)
			if os.path.exists(path): return path
			path_part, location = parse_file_location(c, line_number_only=line_only)
			if location is not None and path_part != SAME_FILE_PATH:
				path = self.abs_path(path_part)
				if os.path.exists(path): return path
		return None

	def get_selection(self, region) -> str:
		"""Returns selection. If selection contains no characters, expands it
		until hitting delimiter chars.
		"""
		start: int = region.begin()
		end: int = region.end()

		if start != end:
			sel: str = self.view.substr(sublime.Region(start, end))
			return sel.strip()

		# nothing is selected, so expand selection to nearest delimiters
		view_size: int = self.view.size()
		delimiters = list(self.config["delimiters"])

		# move the selection back to the start of the url
		while start > 0:
			if self.view.substr(start - 1) in delimiters:
				break
			start -= 1

		# move end of selection forward to the end of the url
		while end < view_size:
			if self.view.substr(end) in delimiters:
				break
			end += 1
		sel = self.view.substr(sublime.Region(start, end))
		return sel.strip()

	def find_selection(self, region=None) -> "sublime.Region":
		"""Smarter expansion than get_selection: handles enclosing delimiter pairs
		(quotes, backticks, brackets) and deep-link tokens (path:42, path:"text",
		path:/regex/).
		"""
		s = region if region is not None else self.view.sel()[0]
		start = s.a
		end = s.b

		if start != end:
			return sublime.Region(start, end)

		# A deep link whose regex/search body holds spaces or quotes can't be found by
		# either branch below, so match the whole token on the line first.
		line_region = self.view.line(start)
		line_text = self.view.substr(line_region)
		line_begin = line_region.begin()
		col = start - line_begin
		# An inline markdown link resolves to its target from anywhere inside it,
		# label and brackets included, so check it before the generic scans.
		span = find_markdown_link_span(line_text, col)
		if span is None:
			span = find_deep_link_span(line_text, col)
		if span is None:
			span = find_scheme_url_span(line_text, col)
		if span is not None:
			return sublime.Region(line_begin + span[0], line_begin + span[1])

		# If the cursor sits inside an enclosing pair, that pair defines the token —
		# unless the wrapped text doesn't resolve while the bare token under the
		# cursor does, as in an annotated list item where the quotes wrap path *and*
		# prose: - "~/txt/notes.txt — reference for this prompt"
		enclosing = find_enclosing_span(line_text, col)
		if enclosing is not None:
			wrapped = sublime.Region(line_begin + enclosing[0], line_begin + enclosing[1])
			if self._resolves_strictly(self.view.substr(wrapped).strip()):
				return wrapped
			bare = self._scoped_bare_region(start, end, line_text, line_begin)
			if self._resolves_strictly(self.view.substr(bare).strip()):
				return bare
			return wrapped

		return self._assignment_side_region(self._scoped_bare_region(start, end, line_text, line_begin), start)

	def _assignment_side_region(self, region: "sublime.Region", pos: int) -> "sublime.Region":
		"""The ``=``-separated side of ``region`` holding ``pos``, when only that side resolves.

		``=`` isn't a token terminator (it's all over URL query strings), so
		``alias netlog=~/code/script/netlog`` or ``--config=~/a.toml`` select whole and
		resolve to nothing. Narrow to the side under the cursor if it's a real path.
		"""
		text = self.view.substr(region)
		if "=" not in text or self._resolves_strictly(text.strip()): return region
		col = pos - region.begin()
		lo = text.rfind("=", 0, col) + 1
		hi = text.find("=", col)
		if hi == -1: hi = len(text)
		if not self._resolves_strictly(text[lo:hi].strip()): return region
		return sublime.Region(region.begin() + lo, region.begin() + hi)

	def _scoped_bare_region(self, start: int, end: int, line_text: str, line_begin: int) -> "sublime.Region":
		"""Bare token that also stops at the ``scope_stop`` selector, e.g. a comment marker glued to a path.

		Falls back to the plain token when the scoped one is empty (cursor on the marker) or
		the marker really was part of the path: ``//etc/hosts`` resolves, ``etc/hosts`` doesn't.
		"""
		bare = self._bare_token_region(start, end, line_text, line_begin)
		stop = self.config.get("scope_stop") or ""
		if not stop: return bare
		scoped = self._bare_token_region(start, end, line_text, line_begin, stop)
		scoped_text = self.view.substr(scoped).strip()
		if not scoped_text: return bare
		if not self._resolves_strictly(scoped_text) and self._resolves_strictly(self.view.substr(bare).strip()): return bare
		return scoped

	def _bare_token_region(self, start: int, end: int, line_text: str, line_begin: int, scope_stop: str = "") -> "sublime.Region":
		"""Expand ``start``/``end`` outward over an unwrapped token, stopping at TOKEN_TERMINATORS
		and, when given, at chars matching the ``scope_stop`` selector.

		Deep-link suffixes (``:42``, ``:"text"``, ``:/regex/``) stay attached, as do
		``${VAR}`` braces and backslash-escaped chars.
		"""
		view_size = self.view.size()
		terminator = TOKEN_TERMINATORS
		skip = _var_brace_indices(line_text)

		# ${VAR} braces are part of the path, so they never terminate the token
		def is_term(pos: int) -> bool:
			"""True if the char at view position ``pos`` ends the bare token."""
			if scope_stop and self.view.match_selector(pos, scope_stop): return True
			return self.view.substr(pos) in terminator and (pos - line_begin) not in skip

		# walk back to nearest terminator (treat backslash-escaped chars as part of the token)
		while (
			start > 0
			and (not is_term(start - 1) or (start >= 2 and self.view.substr(start - 2) == "\\"))
			and not (self.view.classify(start) & sublime.CLASS_LINE_START)
		):
			start -= 1

		# walk forward; once past a deep-link ':' separator, bracketed contents
		# ("..." or /.../) keep being included until the closing delim.
		loc_delim: str | None = None
		passed_sep = False
		in_url = "://" in self.view.substr(sublime.Region(start, end))
		while end < view_size:
			if self.view.classify(end) & sublime.CLASS_LINE_END:
				break
			c = self.view.substr(end)
			if loc_delim:
				if c == loc_delim and not (end >= 1 and self.view.substr(end - 1) == "\\"):
					end += 1
					break
				end += 1
				continue
			if c == ":" and end + 2 < view_size and self.view.substr(end + 1) == "/" and self.view.substr(end + 2) == "/":
				in_url = True
			if (
				not passed_sep
				and not in_url
				and c == ":"
				and end + 1 < view_size
				and _starts_loc_suffix(self.view.substr(end + 1), self.view.substr(end + 2))
			):
				passed_sep = True
				end += 1
				if end < view_size and self.view.substr(end) in ('/', '"'):
					loc_delim = self.view.substr(end)
					end += 1
				continue
			if is_term(end) and not (end >= 1 and self.view.substr(end - 1) == "\\"):
				break
			end += 1

		return sublime.Region(start, end)

	def selection(self) -> str:
		"""Convenience: text of find_selection() with surrounding whitespace stripped."""
		return self.view.substr(self.find_selection()).strip()

	def _resolves_strictly(self, text: str | None) -> bool:
		"""True if ``text`` exists on disk or carries an explicit URL scheme.

		Deliberately stricter than ``_is_resolvable``: it skips the bare-domain
		heuristic, since ``is_url`` accepts anything ending in a TLD-shaped
		extension (``file.py``, ``~/OneDrive-amazon.com/Q``). find_selection uses it
		to decide whether an enclosing pair really wraps the thing to open, and a
		false positive there would pick the wrong region.
		"""
		if not text or not text.strip():
			return False
		text = strip_enclosing_pair(text.strip())
		# a scheme only makes it a URL if it's a single token — prose around a URL isn't one
		if "://" in text and len(text.split()) == 1 and not text.lower().startswith("file://"):
			return True
		if text.lower().startswith("file://"):
			text = strip_file_scheme(text)
		path, _ = parse_file_location(text)
		path = os.path.expandvars(os.path.expanduser(path))
		if os.path.exists(path):
			return True
		base = os.path.dirname(self.view.file_name() or "")
		return bool(base) and os.path.exists(os.path.normpath(os.path.join(base, path)))

	def _is_resolvable(self, url: str | None) -> bool:
		"""True if url is a web URL, matches a domain pattern, or resolves to a file/dir.

		Used as a guard for the line-start scan heuristic in run().
		"""
		if not url or not url.strip():
			return False
		url = url.strip()
		if url.lower().startswith("file://"):
			url = strip_file_scheme(url)
		elif "://" in url:
			return True
		if is_url(url):
			return True
		# strip a deep-link suffix before checking the file system
		url_part, _ = parse_file_location(url)
		url_part = os.path.expandvars(os.path.expanduser(url_part))
		if os.path.exists(url_part):
			return True
		try:
			file_name = self.view.file_name() or ""
			rel = os.path.normpath(os.path.join(os.path.dirname(file_name), url_part))
			if os.path.exists(rel):
				return True
		except (TypeError, AttributeError):
			pass
		return False

	def clipboard_prefill(self) -> str:
		"""Clipboard text to prefill the "Use Input" panel, or "" if it isn't a path or URL.

		Accepts anything that resolves on disk (including a ``path:42`` deep link, and
		paths containing spaces), plus single tokens that merely look path-ish so a
		not-yet-created path can still be edited. Prose, multi-line, and oversized
		clipboards open the panel empty.
		"""
		raw = (sublime.get_clipboard(CLIPBOARD_PREFILL_MAX) or "").strip()
		if not raw or "\n" in raw:
			return ""
		raw = strip_enclosing_pair(raw)
		if raw.lower().startswith("file://"):
			raw = strip_file_scheme(raw)
		return raw if self._is_resolvable(raw) or looks_like_path(raw) else ""

	def _scan_line_for_url(self, pos: int) -> str | None:
		"""Scan rightward from pos to end of line, return first resolvable token.

		An inline markdown link wins over the token walk, since its target is explicit
		and often unwalkable — a label with spaces (``[my notes](~/a b.txt)``) or an
		in-page anchor (``[Leader's Priorities](#leaders-priorities)``) splits into
		tokens that resolve as nothing.
		"""
		line = self.view.line(pos)
		line_text = self.view.substr(line)
		col = pos - line.begin()
		span = find_next_markdown_link_span(line_text, col)
		if span is not None:
			return line_text[span[0] : span[1]]
		rest = line_text[col:]
		for token in re.split(r"\s+", rest):
			if not token:
				continue
			# strip a surrounding delimiter pair
			token = strip_enclosing_pair(token)
			if token and self._is_resolvable(token):
				return token
		return None

	def parse_file_location(self, url: str) -> tuple[str, dict | None]:
		"""Instance wrapper that reads ``deep_link_line_number_only`` from config."""
		try:
			line_only = self.config.get("deep_link_line_number_only", False)
		except (AttributeError, TypeError):
			settings_obj = sublime.load_settings("open_url.sublime-settings")
			line_only = settings_obj.get("deep_link_line_number_only", False)
		return parse_file_location(url, line_number_only=line_only)

	def open_file_at_location(self, path: str, location: dict | None) -> None:
		"""Open a file in Sublime, optionally jumping to a deep-link location."""
		window = self.view.window()
		if location is None:
			window.open_file(path)
			return
		if location["type"] == "line":
			window.open_file("%s:%d:0" % (path, location["value"]), sublime.ENCODED_POSITION)
			return
		if location["type"] == "range":
			# open via ENCODED_POSITION so we land on the first line, then expand
			# the selection to the full range once the view finishes loading.
			window.open_file("%s:%d:0" % (path, location["start"]), sublime.ENCODED_POSITION)
			view = window.find_open_file(path) if hasattr(window, "find_open_file") else None
			if view is None:
				view = window.active_view()
			self._navigate_when_loaded(view, location)
			return
		view = window.open_file(path)
		self._navigate_when_loaded(view, location)

	def goto_heading_anchor(self, anchor: str) -> bool:
		"""Move the cursor to the heading in this view matching the ``#slug`` ``anchor``.

		Returns False when no heading matches, so ``handle`` can carry on as before.
		"""
		view = self.view
		anchor = remove_trailing_delimiters(anchor, self.config["trailing_delimiters"])
		row = find_heading_slug_row(view.substr(sublime.Region(0, view.size())), anchor)
		if row is None: return False
		target = view.text_point(row, 0)
		view.sel().clear()
		view.sel().add(sublime.Region(target))
		view.show_at_center(target)
		return True

	def _navigate_when_loaded(self, view, location: dict) -> None:
		"""Poll until ``view`` finishes loading, then dispatch to ``_navigate_in_view``."""
		if view.is_loading():
			sublime.set_timeout(lambda: self._navigate_when_loaded(view, location), 100)
		else:
			self._navigate_in_view(view, location)

	def _navigate_in_view(self, view, location: dict) -> None:
		"""Move the selection in ``view`` to the deep-link ``location`` (range, search, or regex)."""
		if location["type"] == "range":
			# Select all text from start of `start` line through end of `end` line.
			start = max(0, location["start"] - 1)
			end = max(start, location["end"] - 1)
			begin_pt = view.text_point(start, 0)
			# end of `end` line: text_point of next row, then back up one char if not at EOF
			end_line_pt = view.text_point(end, 0)
			end_line = view.line(end_line_pt)
			target = sublime.Region(begin_pt, end_line.end())
			view.sel().clear()
			view.sel().add(target)
			view.show_at_center(target)
			return

		if location["type"] == "search":
			pattern = re.escape(location["value"])
			flags = sublime.IGNORECASE
		elif location["type"] == "regex":
			pattern = location["value"]
			flags = 0
		else:
			return

		line_hint = location.get("line")

		# Collect all matches; if a line hint is present, pick the one whose
		# row is closest to it. Otherwise take the first match (as before).
		matches: list = []
		scan_from = 0
		size = view.size()
		while scan_from < size:
			r = view.find(pattern, scan_from, flags)
			if r is None or r.empty():
				break
			matches.append(r)
			scan_from = r.end()
			# safety: don't loop forever on a zero-width match
			if scan_from <= r.begin():
				scan_from = r.begin() + 1

		chosen = None
		if matches:
			if line_hint is None:
				chosen = matches[0]
			else:
				target_row = max(0, line_hint - 1)
				chosen = min(matches, key=lambda r: abs(view.rowcol(r.begin())[0] - target_row))

		if chosen is not None:
			view.sel().clear()
			view.sel().add(chosen)
			view.show_at_center(chosen)
		elif line_hint is not None:
			# pattern didn't match anywhere — fall back to the line hint
			line_region = view.text_point(max(0, line_hint - 1), 0)
			target = sublime.Region(line_region, line_region)
			view.sel().clear()
			view.sel().add(target)
			view.show_at_center(target)
		else:
			sublime.message_dialog("Location Not Found: %s" % location["value"])

	def file_path(self):
		"""Return the directory containing the current view's file, or ``None`` if unsaved."""
		path = self.view.file_name()
		if path:  # this file has been saved to disk
			return os.path.dirname(path)
		return None

	def project_path(self):
		"""Return the first folder of the current Sublime project, or ``None`` if not in a project."""
		project = self.view.window().project_data()
		if project is None:
			return None
		try:
			return os.path.expanduser(project["folders"][0]["path"])
		except Exception:
			return None

	def abs_path(self, path: str) -> str:
		"""Normalizes path, and attempts to convert path into absolute path."""
		path = os.path.normcase(os.path.expandvars(os.path.expanduser(path)))
		if os.path.isabs(path):
			return path

		file_path = self.file_path()
		if file_path:
			abs_path = os.path.join(file_path, path)
			if os.path.exists(abs_path):  # if file relative to current view exists, open it, else continue
				return abs_path

		project_path = self.project_path()
		if project_path is None:  # nothing more to try
			return path
		return os.path.join(project_path, path)

	def prepare_args_and_run(self, opener: dict, path: str):
		"""Build the subprocess invocation for ``opener`` and run it.

		Honors:
		- ``commands`` as a sentinel string (dispatched in-process)
		- ``commands`` as an argv array or shell string with ``$url`` substitution
		- ``terminal`` / ``pause`` (wrap in xterm/cmd.exe with optional pause)
		- ``pre_command`` (prepended to the command)
		- ``kwargs.cwd`` magic values ``project_root`` and ``current_file``
		"""
		commands = opener.get("commands", [])

		# Sentinel commands dispatched in-process (no subprocess).
		if isinstance(commands, str) and commands in BUILTIN_COMMANDS:
			self._run_builtin(commands, path)
			return

		kwargs = opener.get("kwargs", {})
		terminal = bool(opener.get("terminal"))
		pause = bool(opener.get("pause"))
		pre_command = opener.get("pre_command")

		cwd = kwargs.get("cwd")
		if cwd == "project_root":
			project_path = self.project_path()
			if project_path:
				kwargs["cwd"] = project_path
		if cwd == "current_file":
			file_path = self.file_path()
			if file_path:
				kwargs["cwd"] = file_path

		if isinstance(commands, str):
			# String form: shell=True, $url substitution OR auto-append.
			base = commands.replace("$url", path) if "$url" in commands else f"{commands} {path}"
			if pre_command:
				base = f"{pre_command} {base}"
			if terminal:
				wrapped, extra = _wrap_in_terminal(["sh", "-c", base], pause=pause)
				kwargs = dict(kwargs)
				kwargs.update(extra)
				kwargs["shell"] = False
				self.run_subprocess(wrapped, kwargs)
			else:
				kwargs["shell"] = True
				self.run_subprocess(base, kwargs)
			return

		# Array form: $url substitution OR auto-append.
		has_url = any("$url" in command for command in commands)
		if has_url:
			args = [command.replace("$url", path) for command in commands]
		else:
			args = commands + [path]
		if pre_command:
			args = [pre_command] + args
		if terminal:
			wrapped, extra = _wrap_in_terminal(args, pause=pause)
			kwargs = dict(kwargs)
			kwargs.update(extra)
			self.run_subprocess(wrapped, kwargs)
		else:
			self.run_subprocess(args, kwargs)

	def _run_builtin(self, name: str, path: str) -> None:
		"""Dispatch a sentinel builtin command name."""
		if name == "edit_in_sublime":
			self.open_file_at_location(path, None)
			return
		if name == "open_in_new_window":
			self._open_in_new_window(path)
			return
		if name == "system_open":
			self._system_open(path)
			return
		if name == "add_to_project":
			self._add_to_project(path)
			return

	def _open_in_new_window(self, path: str) -> None:
		"""Open ``path`` in a Sublime window using the running ST instance.

		On macOS the GUI binary at executable_path() doesn't fully load folders
		through the project machinery (so on_load_project_async listeners may
		not fire), and shelling out to ``subl`` from PATH risks launching a
		different ST build. We rewrite executable_path() to the bundled
		SharedSupport/bin/subl so the same running instance handles the open
		with full project events.
		"""
		executable = sublime.executable_path()
		if sublime.platform() == "osx":
			app_path = executable[: executable.rfind(".app/") + 5]
			executable = app_path + "Contents/SharedSupport/bin/subl"

		path = os.path.abspath(path)
		args = [executable]
		if os.path.isfile(path):
			args.append(os.path.dirname(path))
		args.append(path)
		cwd = args[1] if os.path.isfile(path) else path
		subprocess.Popen(args, **no_window({"cwd": cwd}))

	def _system_open(self, path: str) -> None:
		"""Hand ``path`` off to the OS default opener."""
		system_open(path)

	def _add_to_project(self, folder: str) -> None:
		"""Append ``folder`` to the current Sublime window's project folder list."""
		window = self.view.window()
		data = window.project_data() or {}
		folders = list(data.get("folders") or [])
		folders.append({"path": folder})
		data["folders"] = folders
		window.set_project_data(data)

	def run_subprocess(self, args, kwargs):
		"""Run ``args`` in a background thread so the UI doesn't block.

		The exit code is deliberately ignored: Windows ``explorer`` returns 1 even
		when it opened the folder fine, and under ``check_call`` that raised inside
		the worker thread, so every reveal printed a traceback to the console
		(issue #75). The child's own stderr still reaches the console.
		"""

		def sp(args, kwargs):
			"""Worker target that invokes the subprocess."""
			subprocess.call(args, **no_window(kwargs))

		threading.Thread(target=sp, args=(args, kwargs)).start()

	def open_tab(self, url: str) -> None:
		"""Open ``url`` in a browser tab on a background thread; surface friendly errors via dialogs."""
		browser = self.config["web_browser"]
		browser_path = self.config["web_browser_path"]

		def ot(url, browser, browser_path):
			"""Worker target that resolves the browser and opens the tab."""
			if browser_path:
				if not webbrowser.get(browser_path).open(url):
					sublime.error_message(f'Could not open tab using your "web_browser_path" setting: {browser_path}')
				return
			try:
				controller = webbrowser.get(browser or None)
			except Exception:
				e = 'Python couldn\'t find the "{}" browser. Change "web_browser" in Open URL\'s settings.'
				sublime.error_message(e.format(browser or "default"))
				return
			controller.open_new_tab(url)

		threading.Thread(target=ot, args=(url, browser, browser_path)).start()

	def modify_or_search_action(self, term: str):
		"""Not a URL and not a local path; show a quick panel of web_searchers, with ``modify path`` as the last entry."""
		searchers = self.config["web_searchers"]
		opts = [f'{s["label"]} ({term})' for s in searchers]
		opts.append(f"modify path ({term})")
		sublime.active_window().show_quick_panel(
			opts,
			lambda idx: self.modify_or_search_done(idx, searchers, term),
			0,
			-1,
			None,
			placeholder=panel_placeholder("search", term),
		)

	def modify_or_search_done(self, idx: int, searchers, term: str):
		"""Quick-panel callback for ``modify_or_search_action``: run a chosen web_searcher, or edit the term (last entry)."""
		if idx < 0:
			return
		if idx >= len(searchers):
			# last entry: modify path
			self.view.window().show_input_panel("URL or path:", term, self.url_search_modified, None, None)
			return
		searcher = searchers[idx]
		self.open_tab(
			"{}{}".format(
				searcher.get("url"),
				quote(term.encode(searcher.get("encoding", "utf-8"))),
			)
		)

	def url_search_modified(self, text: str):
		"""Call open_url again on modified path."""
		try:
			self.view.run_command("open_url", {"url": text})
		except ValueError:
			pass

	def other_action(self, path: str, openers: list[dict], show_menu: bool):
		"""Show the action menu (or auto-pick the first opener) for non-file/non-folder text matching ``other_custom_commands``."""
		if openers and not show_menu:
			self.other_done(0, openers, path)
			return

		opts = [opener.get("label") for opener in openers]
		sublime.active_window().show_quick_panel(
			opts,
			lambda idx: self.other_done(idx, openers, path),
			0,
			-1,
			None,
			placeholder=panel_placeholder("other", path),
		)

	def other_done(self, idx, openers, path):
		"""Quick-panel callback for ``other_action``: invoke the chosen opener."""
		if idx < 0:
			return
		opener = openers[idx]
		self.prepare_args_and_run(opener, path)

	def folder_action(self, folder: str, show_menu: bool, raw_folder: str):
		"""Choose from folder actions."""
		openers = match_openers(self.config["folder_custom_commands"], folder)

		autoactions = self.config.get("autoactions") or []
		idx, mode = select_default_opener(autoactions, openers, folder, is_folder=True)
		if mode == "auto" and idx is not None:
			self.folder_done(idx, openers, folder, raw_folder)
			return

		if openers and not show_menu:
			self.folder_done(0, openers, folder, raw_folder)
			return

		opts = [*[opener.get("label") for opener in openers], "search..."]
		sublime.active_window().show_quick_panel(
			opts,
			lambda i: self.folder_done(i, openers, folder, raw_folder),
			0,
			idx if mode == "menu" and idx is not None else -1,
			None,
			placeholder=panel_placeholder("folder", folder),
		)

	def folder_done(self, idx: int, openers: list[dict], folder: str, raw_folder: str):
		"""Quick-panel callback for ``folder_action``: invoke the chosen opener or fall through to search."""
		if idx < 0:
			return
		if idx >= len(openers):
			self.modify_or_search_action(raw_folder)

		opener = openers[idx]
		if sublime.platform() == "windows":
			folder = os.path.normcase(folder)
		self.prepare_args_and_run(opener, folder)

	def file_action(self, path: str, show_menu: bool, raw_path: str, location: dict | None = None) -> None:
		"""Edit file or choose from file actions."""
		openers = match_openers(self.config["file_custom_commands"], path)

		# autoactions index space matches file_done: 0=edit, 1..n=openers, n+1=search...
		autoactions = self.config.get("autoactions") or []
		# the "edit" pseudo-opener is index 0; user-defined openers are 1..n
		synthetic = [{"label": "edit"}, *openers]
		auto_idx, auto_mode = select_default_opener(autoactions, synthetic, path, is_folder=False)
		if auto_mode == "auto" and auto_idx is not None:
			self.file_done(auto_idx, openers, path, raw_path, location)
			return

		if not show_menu:
			self.open_file_at_location(path, location)
			return

		opts = ["edit", *[opener.get("label") for opener in openers], "search..."]
		sublime.active_window().show_quick_panel(
			opts,
			lambda idx: self.file_done(idx, openers, path, raw_path, location),
			0,
			auto_idx if auto_mode == "menu" and auto_idx is not None else -1,
			None,
			placeholder=panel_placeholder("file", path, location),
		)

	def file_done(self, idx: int, openers: list[dict], path: str, raw_path: str, location: dict | None = None):
		"""Quick-panel callback for ``file_action``.

		Index 0 is the synthetic ``edit`` entry (open in Sublime, honoring deep-link ``location``).
		Indices 1..n correspond to ``openers``. Index n+1 falls through to the modify/search panel.
		"""
		if idx < 0:
			return
		if idx == 0:
			self.open_file_at_location(path, location)
			return
		if idx >= len(openers) + 1:
			self.modify_or_search_action(raw_path)

		opener = openers[idx - 1]
		if sublime.platform() == "windows":
			path = os.path.normcase(path)
		self.prepare_args_and_run(opener, path)


def apply_path_transform(file_path: str, transform: str) -> tuple[str | None, str | None]:
	"""Run ``transform`` as a shell command, replacing {path} with shlex-quoted file_path.

	Returns (transformed_path, error_message). On success the second element is None;
	on failure the first is None and the second describes what went wrong.
	"""
	cmd = transform.replace("{path}", shlex.quote(file_path))
	try:
		result = subprocess.run(cmd, shell=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **no_window())
	except Exception as e:
		return (None, "copy_path_transform error: %s" % e)
	stdout = result.stdout.decode("utf-8", errors="replace").strip()
	stderr = result.stderr.decode("utf-8", errors="replace").strip()
	if result.returncode != 0:
		return (None, "copy_path_transform failed (exit %d): %s" % (result.returncode, stderr or stdout))
	return (stdout, None)


_RANGE_RE = re.compile(r"^(\d+)-(\d+)$")

# Glyphs prefixing a quick-panel placeholder, by what the cascade resolved the text to.
# Plain BMP symbols only: a coding font has to render these, so no control pictures.
PANEL_GLYPHS = {"file": "\U0001f4c4", "folder": "\U0001f4c1", "other": "\u25c6", "search": "\U0001f50d"}


def shorten_home(path: str) -> str:
	"""``/Users/me/a/b`` -> ``~/a/b``. Display only — never fed back into the filesystem."""
	home = os.path.expanduser("~")
	if path == home:
		return "~"
	if path.startswith(home + os.sep):
		return "~" + path[len(home) :]
	return path


def format_location(location: dict | None) -> str:
	"""A deep link's location as the suffix that produced it (``:42``, ``:1-9``, ``:"txt"``, ``:/re/``)."""
	if not location:
		return ""
	kind = location.get("type")
	if kind == "line":
		return ":%s" % location["value"]
	if kind == "range":
		return ":%s-%s" % (location["start"], location["end"])
	line = ":%s" % location["line"] if location.get("line") else ""
	if kind == "search":
		return '%s:"%s"' % (line, location["value"])
	if kind == "regex":
		return "%s:/%s/" % (line, location["value"])
	return ""


def panel_placeholder(kind: str, target: str, location: dict | None = None) -> str:
	"""Placeholder line for a quick panel: what the cascade actually resolved, not what was selected.

	The menu lists actions ("edit", "reveal"), which say nothing about *which* candidate won after
	aliases x search_paths x file_prefixes x file_suffixes. This is that answer.
	"""
	shown = shorten_home(target) if kind in ("file", "folder") else target
	return "%s %s%s" % (PANEL_GLYPHS.get(kind, ""), shown, format_location(location))


def parse_file_location(url: str, line_number_only: bool = False) -> tuple[str, dict | None]:
	"""Split path:location syntax. Web URLs are returned unchanged.

	Returns (path, location_dict) where location_dict is one of:
	  {"type": "line",   "value": int}                        — ":42"
	  {"type": "range",  "start": int, "end": int}            — ":123-320"
	  {"type": "search", "value": str, "line": int|None}      — ':"text"'  or  ':42:"text"'
	  {"type": "regex",  "value": str, "line": int|None}      — ':/regex/' or  ':42:/regex/'
	or None if no valid location suffix is present.

	The combined form ``path:N:/regex/`` (or ``path:N:"text"``) attaches the
	line-number hint to a regex/search location so navigation can prefer the
	match nearest line N when the pattern is ambiguous.
	"""
	if "://" in url:
		return (url, None)
	sep_idx = find_loc_sep(url, line_number_only=line_number_only)
	if sep_idx == -1:
		return (url, None)
	raw_path = url[:sep_idx]
	loc_token = url[sep_idx + 1 :]

	# combined form: path may itself end with :N where N is a line number
	line_hint: int | None = None
	if not line_number_only:
		inner_sep = find_loc_sep(raw_path, line_number_only=True)
		if inner_sep != -1 and raw_path[inner_sep + 1 :].isdigit():
			line_hint = int(raw_path[inner_sep + 1 :])
			raw_path = raw_path[:inner_sep]

	raw_path = strip_enclosing_pair(raw_path)

	if loc_token.isdigit():
		return (raw_path, {"type": "line", "value": int(loc_token)})

	# range form: ":123-320" — select all lines from start to end (inclusive)
	range_match = _RANGE_RE.match(loc_token)
	if range_match:
		start = int(range_match.group(1))
		end = int(range_match.group(2))
		return (raw_path, {"type": "range", "start": start, "end": end})

	if loc_token.startswith('"') and loc_token.endswith('"') and len(loc_token) >= 2:
		return (raw_path, {"type": "search", "value": loc_token[1:-1], "line": line_hint})
	if loc_token.startswith("/") and loc_token.endswith("/") and len(loc_token) >= 2:
		return (raw_path, {"type": "regex", "value": loc_token[1:-1], "line": line_hint})
	return (url, None)


DEEP_LINK_ANCHOR_UNITS: frozenset[str] = frozenset({"words", "chars"})
DEEP_LINK_ANCHOR_DEFAULTS = {"words": 5, "chars": 40}


def read_anchor_config(config) -> tuple[str, int, int | None]:
	"""Resolve ``deep_link_anchor_unit`` / ``_length`` / ``_min_length`` from settings.

	Accepts a Settings object or a plain dict. An unknown unit falls back to "words";
	a missing/non-positive/non-integer length falls back to that unit's default. The
	min only applies to "chars" and is None (plain cut) unless it's a positive int
	below the length.
	"""
	unit = config.get("deep_link_anchor_unit", "words")
	if unit not in DEEP_LINK_ANCHOR_UNITS:
		unit = "words"
	length = config.get("deep_link_anchor_length", None)
	if not isinstance(length, int) or isinstance(length, bool) or length < 1:
		length = DEEP_LINK_ANCHOR_DEFAULTS[unit]
	min_length = config.get("deep_link_anchor_min_length", None)
	if unit != "chars" or not isinstance(min_length, int) or isinstance(min_length, bool) or not 1 <= min_length < length:
		min_length = None
	return (unit, length, min_length)


def build_anchor_regex(line_text: str, unit: str = "words", length: int = 5, min_length: int | None = None) -> str:
	"""Escaped regex body anchoring a deep link to the start of ``line_text``.

	``unit`` is "words" (the first ``length`` whitespace-separated words) or "chars"
	(the first ``length`` characters, which may cut mid-word). With ``min_length``,
	"chars" backs off to the last word boundary within ``length``, unless that would
	leave fewer than ``min_length`` chars, in which case it hard-cuts. Either way the result
	is right-trimmed so it never ends in a gap. Single spaces stay literal to keep
	the link readable; any other whitespace run becomes ``\\s+``, else the regex
	wouldn't match the very line it was copied from.

	``line_text`` is expected already stripped, so parts[0] is always a word.
	"""
	if unit == "chars":
		text = line_text[:length].rstrip()
		if min_length and len(line_text) > length and not line_text[length - 1].isspace() and not line_text[length].isspace():  # cut lands mid-word
			snapped = re.sub(r"\S*$", "", text).rstrip()
			if len(snapped) >= min_length: text = snapped
	else:
		parts = re.split(r"(\s+)", line_text)  # words at even indexes, gaps at odd
		text = "".join(parts[: max(1, length * 2 - 1)]).rstrip()
	out = ""
	for i, part in enumerate(re.split(r"(\s+)", text)):
		if i % 2:
			out += " " if part == " " else r"\s+"
		else:
			out += re.sub(r"([.^$*+?{}[\]\\|()/])", r"\\\1", part)
	return out


def _settings_obj():
	"""Return the live ``open_url.sublime-settings`` Settings object (User-merged)."""
	return sublime.load_settings("open_url.sublime-settings")


class SelectUrlCommand(sublime_plugin.TextCommand):
	"""Expand cursor to URL/path boundaries, add to selection, copy to clipboard."""

	def run(self, edit=None, url: str | None = None) -> None:
		"""Run ``select_url``: expand the cursor and copy the result."""
		# Bind a transient config so OpenUrlCommand.find_selection sees delimiters.
		helper = OpenUrlCommand(self.view)
		helper.config = merge_settings(self.view.window(), settings_keys)
		region = helper.find_selection()
		self.view.sel().add(region)
		sublime.set_clipboard(self.view.substr(region).strip())

	def is_enabled(self) -> bool:
		"""``select_url`` only makes sense in a view context."""
		return self.view is not None


class CopyDeepLinkCommand(sublime_plugin.TextCommand):
	"""Copy ``file_path:location`` deep link for the current cursor / selection.

	Output forms based on selection state:
	  - text selected      → file_path:LINE:"selected text"
	  - empty + non-blank  → file_path:LINE:/^line prefix/         (regex anchor,
	    words joined by a literal space; non-single-space gaps become \\s+)
	  - empty + blank line → file_path:LINE                       (line number only)
	The line-number hint is included with regex/search forms so navigation
	can prefer the match nearest that line when the pattern is ambiguous.
	How much of the line the anchor covers is set by ``deep_link_anchor_unit``
	("words" or "chars"), ``deep_link_anchor_length``, and (chars only)
	``deep_link_anchor_min_length``.
	Setting ``deep_link_line_number_only`` collapses all three to line numbers.
	Setting ``copy_path_transform`` pipes file_path through a shell command first.
	Setting ``copy_path_wrap_char`` encloses the copied link (backtick by default),
	the copy-side mirror of ``plain_text_path_wrap_char``.
	"""

	def run(self, edit=None) -> None:
		"""Run ``copy_deep_link``: emit ``path``, ``path:LINE``, ``path:LINE:/regex/``, or ``path:LINE:"text"``."""
		file_path = self.view.file_name()
		if not file_path:
			sublime.status_message("File has no path")
			return

		config = _settings_obj()
		transform = config.get("copy_path_transform", "")
		if transform:
			new_path, err = apply_path_transform(file_path, transform)
			if err is not None:
				sublime.status_message(err)
				print("open_url " + err)
				return
			file_path = new_path or ""

		line_only = config.get("deep_link_line_number_only", False)
		sel = self.view.sel()[0]
		if not sel.empty():
			line_num = self.view.rowcol(sel.begin())[0] + 1
			if line_only:
				link = "%s:%d" % (file_path, line_num)
			else:
				link = '%s:%d:"%s"' % (file_path, line_num, self.view.substr(sel))
		else:
			cursor = sel.begin()
			line_num = self.view.rowcol(cursor)[0] + 1
			line_raw = self.view.substr(self.view.line(cursor))
			line_text = line_raw.strip()
			if not line_text or line_only:
				link = "%s:%d" % (file_path, line_num)
			else:
				has_leading = line_raw != line_raw.lstrip()
				unit, length, min_length = read_anchor_config(config)
				escaped = build_anchor_regex(line_text, unit, length, min_length)
				prefix = r"^\s*" if has_leading else "^"
				link = "%s:%d:/%s%s/" % (file_path, line_num, prefix, escaped)

		link = wrap_for_copy(link, config, has_loc_suffix=link != file_path)
		sublime.set_clipboard(link)
		sublime.status_message("Copied: %s" % link)


class CopyTransformedPathCommand(sublime_plugin.TextCommand):
	"""Copy current file path through ``copy_path_transform``. Hidden when unset.

	The result is enclosed per ``copy_path_wrap_char`` when it contains chars that
	would break token re-selection (a bare path with no spaces is copied as-is).
	"""

	def run(self, edit=None) -> None:
		"""Run ``copy_transformed_path``: pipe the current file's path through ``copy_path_transform`` and copy it."""
		file_path = self.view.file_name()
		if not file_path:
			sublime.status_message("File has no path")
			return
		config = _settings_obj()
		transform = config.get("copy_path_transform", "")
		if not transform:
			sublime.status_message("copy_path_transform is not configured")
			return
		new_path, err = apply_path_transform(file_path, transform)
		if err is not None:
			sublime.status_message(err)
			print("open_url " + err)
			return
		new_path = wrap_for_copy(new_path or "", config)
		sublime.set_clipboard(new_path)
		sublime.status_message("Copied: %s" % new_path)

	def is_visible(self) -> bool:
		"""Hide this palette entry unless ``copy_path_transform`` is configured."""
		return bool(_settings_obj().get("copy_path_transform", ""))


class SystemOpenThisFileCommand(sublime_plugin.TextCommand):
	"""Hand the path under the cursor, or else the current view's own file, to the OS default opener.

	Same handoff as the ``system_open`` menu action in Open URL, minus the menu. A
	cursor on an existing file/folder path opens that; anywhere else opens the file
	you're editing — handy for previewing markdown/HTML/images in their registered app.
	"""

	def run(self, edit=None) -> None:
		"""Run ``system_open_this_file``: hand the cursor's path (or the current file) to the OS opener."""
		file_path = OpenUrlCommand(self.view).cursor_path() or self.view.file_name()
		if not file_path:
			sublime.status_message("Nothing to open: no path under the cursor and the file has no path")
			return
		system_open(file_path)
		sublime.status_message("System opened: %s" % file_path)



def path_hop_count(path: str) -> int:
	"""Count path segments in ``path``; each ``..`` or ``~`` counts as one hop.

	Used to rank candidate path forms: fewer hops reads as "closer" regardless
	of character length, so ``~/a/b/c`` (4 hops) beats ``../../../../../a/b/c``
	(8 hops). Empty segments and ``.`` (from leading/trailing or doubled
	separators) are ignored.
	"""
	segments = path.replace("\\", "/").split("/")
	return sum(1 for s in segments if s and s != ".")


def select_shortest_path_form(*candidates: str) -> str:
	"""Pick the most readable of several equivalent path forms.

	Ranks by (hop count, then character length): the form with the fewest path
	segments wins, so a ``~/...`` form beats a long ``../../..`` chain even when
	the chain has fewer characters. Length breaks ties; the first candidate wins
	on a full tie.
	"""
	return min(candidates, key=lambda p: (path_hop_count(p), len(p)))


# Chars that terminate a token in OpenUrlCommand.find_selection. If a pasted path
# contains any of these it won't re-select as one token later, so we wrap it in a quote.
_RESELECTION_BREAKERS = TOKEN_TERMINATORS


def wrap_for_reselection(text: str, preferred: str = "", force: bool = False) -> str:
	"""Wrap ``text`` in a quote char if it contains chars that would break re-selection.

	find_selection() stops token expansion at whitespace, brackets, angle/comma,
	and quote chars — so a pasted deep link containing e.g. an apostrophe (from a
	regex like ``team's``) or a space can't be re-selected whole. Wrapping in a
	quote lets find_selection's enclosing-pair branch grab it in one shot. Picks a
	quote char (", ', then `) not already present in the content; if all three
	appear, returns the text unwrapped.

	``preferred`` (from ``plain_text_path_wrap_char``) is tried ahead of those three,
	so plain-text views can match markdown's backticks. ``force`` wraps even when
	nothing would break re-selection — used for deep links, whose ``:`` isn't a
	terminator but which still read better enclosed.
	"""
	if not (force or _RESELECTION_BREAKERS & set(text) or any(q in text for q in "\"'`")):
		return text
	for q in (preferred, '"', "'", "`"):
		if q and q not in text:
			return q + text + q
	return text


def wrap_for_copy(text: str, config=None, has_loc_suffix: bool = False) -> str:
	"""Enclose a path/deep link headed for the clipboard, per ``copy_path_wrap_char``.

	The copy-side mirror of ``plain_text_path_wrap_char``: same rules, applied when
	the link is produced rather than when it's pasted. Wraps when ``text`` holds a
	re-selection breaker, or (with a wrap char set) when it carries a deep-link
	suffix — so ``copy_deep_link`` output lands as one selectable token wherever it
	goes. Set ``copy_path_wrap_char`` to ``""`` to copy bare.

	``paste_relative_path`` strips one enclosing pair off the clipboard, so a
	wrapped link round-trips without doubling up.
	"""
	wrap_char = (config if config is not None else _settings_obj()).get("copy_path_wrap_char", "`")
	if not wrap_char: return text
	return wrap_for_reselection(text, preferred=wrap_char, force=has_loc_suffix)


class PasteRelativePathCommand(sublime_plugin.TextCommand):
	"""Paste clipboard path, converted to whichever has the fewest path segments
	(character length as tiebreak) of:
	- relative path from current file (with symlinks resolved on both sides)
	- tilde-shortened path (~/...)
	- the absolute expansion as-is

	One enclosing pair is stripped off the clipboard first, so a link copied with
	``copy_path_wrap_char`` doesn't come back double-wrapped.

	web URLs (containing ``://``) are pasted as-is. Markdown views auto-wrap
	pastes in backticks (controlled by ``paste_relative_path_markdown_backticks``).
	Outside markdown, results containing chars that would break token re-selection
	(spaces, apostrophes, brackets, etc.) — or carrying a deep-link suffix — are
	wrapped via ``wrap_for_reselection``, preferring ``plain_text_path_wrap_char``
	(a backtick by default, matching markdown).
	"""

	def run(self, edit) -> None:
		"""Run ``paste_relative_path``: paste the clipboard at each cursor, normalized to the shortest form."""
		raw = sublime.get_clipboard().strip()
		if not raw:
			return

		# Unwrap first: copy_path_wrap_char encloses the whole link, suffix included,
		# so splitting before stripping would leave the closing quote in the suffix.
		raw = strip_enclosing_pair(raw).strip()

		if raw.lower().startswith("file://"):
			raw = strip_file_scheme(raw)

		if "://" in raw:
			for region in self.view.sel():
				self.view.replace(edit, region, raw)
			return

		config = _settings_obj()
		line_only = config.get("deep_link_line_number_only", False)
		path_part, loc_suffix = split_path_and_loc_suffix(raw, line_number_only=line_only)

		path_part = strip_enclosing_pair(path_part)

		expanded_path = os.path.expanduser(os.path.expandvars(path_part))

		current_file = self.view.file_name()
		if not current_file:
			for region in self.view.sel():
				self.view.replace(edit, region, raw)
			return

		# tilde_path: computed before realpath so symlinked ~/... stays short
		home = os.path.expanduser("~")
		if expanded_path.startswith(home + os.sep):
			tilde_path = "~" + expanded_path[len(home) :]
		else:
			tilde_path = expanded_path

		current_dir = os.path.realpath(os.path.dirname(current_file))
		abs_path = os.path.realpath(expanded_path)
		try:
			rel_path = os.path.relpath(abs_path, current_dir)
		except ValueError:
			rel_path = abs_path

		# a deep link back into this same file needs no path: ``.:42:/^foo/``
		if loc_suffix and config.get("paste_same_file_dot_link", True) and abs_path == os.path.realpath(current_file):
			result = SAME_FILE_PATH + loc_suffix
		else:
			result = select_shortest_path_form(rel_path, tilde_path) + loc_suffix

		is_markdown = False
		if config.get("paste_relative_path_markdown_backticks", True):
			syntax = self.view.settings().get("syntax", "")
			if syntax and "markdown" in syntax.lower():
				is_markdown = True
				result = "`" + result + "`"
		if not is_markdown:
			wrap_char = config.get("plain_text_path_wrap_char", "`")
			result = wrap_for_reselection(result, preferred=wrap_char, force=bool(wrap_char and loc_suffix))

		regions = list(self.view.sel())
		self.view.sel().clear()
		offset = 0
		for region in regions:
			adjusted = sublime.Region(region.begin() + offset, region.end() + offset)
			self.view.replace(edit, adjusted, result)
			new_pos = adjusted.begin() + len(result)
			self.view.sel().add(sublime.Region(new_pos, new_pos))
			offset += len(result) - region.size()
