#!/usr/bin/env python3
"""
Unit tests for open_url.py that don't require a running Sublime Text instance.

Run with:  python3 tests/test_open_url.py
	   or: python3 -m pytest tests/test_open_url.py -v

This lives in tests/ (not the package root) because Sublime Text loads every
top-level .py in a package as a plugin, and logged 'reloading plugin
open-url.test_open_url' on every change. There's no __init__.py here, so ST
never imports it. The 'sublime' in sys.modules guard below is a second layer:
were this file ever loaded by ST, the entire test body is skipped so ST sees a
no-op module.
"""

import os
import re
import sys
import tempfile
import threading
import types
import unittest

if "sublime" not in sys.modules:
	import importlib
	import importlib.util

	# ---- Mock Sublime Text modules BEFORE importing open_url ----

	_mock_sublime = types.ModuleType("sublime")
	_mock_sublime.CLASS_LINE_START = 4
	_mock_sublime.CLASS_LINE_END = 8
	_mock_sublime.CLASS_WORD_START = 1
	_mock_sublime.CLASS_WORD_END = 2
	_mock_sublime.IGNORECASE = 2
	_mock_sublime.ENCODED_POSITION = 1

	class _MockRegion:
		def __init__(self, a, b=None):
			"""Initialize."""
			self.a = a
			self.b = b if b is not None else a

		def empty(self):
			"""True when the region has zero length."""
			return self.a == self.b

		def begin(self):
			"""Return the lower endpoint of the region."""
			return min(self.a, self.b)

		def end(self):
			"""Return the upper endpoint of the region."""
			return max(self.a, self.b)

		def size(self):
			"""Return the total length of the buffer."""
			return self.end() - self.begin()

		def __repr__(self):
			"""Debug-friendly string representation."""
			return "Region(%d, %d)" % (self.a, self.b)

	class _MockSettings:
		def __init__(self, data=None):
			"""Initialize."""
			self._data = data or {}

		def get(self, key, default=None):
			"""Return the value for ``key`` or ``default`` if absent."""
			return self._data.get(key, default)

	_DEFAULT_SETTINGS = {
		"delimiters": " \t\n\r\"'`,*<>[](){}",
		"trailing_delimiters": ";.:",
		"web_browser": "",
		"web_browser_path": "",
		"web_searchers": [],
		"file_prefixes": [],
		"file_suffixes": [],
		"search_paths": [],
		"aliases": {},
		"file_custom_commands": [],
		"folder_custom_commands": [],
		"other_custom_commands": [],
	}

	_mock_sublime.Region = _MockRegion
	_mock_sublime.load_settings = lambda name: _MockSettings(_DEFAULT_SETTINGS.copy())
	_mock_sublime.set_clipboard = lambda x: None
	_mock_sublime.get_clipboard = lambda size_limit=None: ""
	_mock_sublime.status_message = lambda x: None
	_mock_sublime.error_message = lambda x: None
	_mock_sublime.active_window = lambda: None
	_mock_sublime.set_timeout = lambda fn, ms: fn()
	_mock_sublime.platform = lambda: "osx"
	_mock_sublime.executable_path = lambda: "/Applications/Sublime Text.app/Contents/MacOS/sublime_text"
	_mock_sublime.message_dialog = lambda x: None

	_mock_sublime_plugin = types.ModuleType("sublime_plugin")

	class _MockTextCommand:
		def __init__(self, view):
			"""Initialize."""
			self.view = view

	_mock_sublime_plugin.TextCommand = _MockTextCommand

	sys.modules["sublime"] = _mock_sublime
	sys.modules["sublime_plugin"] = _mock_sublime_plugin

	# ---- Load open_url and lib.url as a package ----
	# open_url.py uses `from .lib.url import is_url`, so we need a package context, and `lib` has to
	# exist as a subpackage of it. This file lives in tests/, so the plugin sources are one level up.
	_here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
	_pkg_name = "open_url_pkg"
	_pkg = types.ModuleType(_pkg_name)
	_pkg.__path__ = [_here]
	sys.modules[_pkg_name] = _pkg

	_lib = types.ModuleType(f"{_pkg_name}.lib")
	_lib.__path__ = [os.path.join(_here, "lib")]
	sys.modules[f"{_pkg_name}.lib"] = _lib
	_pkg.lib = _lib

	_url_spec = importlib.util.spec_from_file_location(f"{_pkg_name}.lib.url", os.path.join(_here, "lib", "url.py"))
	_url_mod = importlib.util.module_from_spec(_url_spec)
	sys.modules[f"{_pkg_name}.lib.url"] = _url_mod
	_url_spec.loader.exec_module(_url_mod)
	_lib.url = _url_mod

	_ou_spec = importlib.util.spec_from_file_location(f"{_pkg_name}.open_url", os.path.join(_here, "open_url.py"))
	open_url = importlib.util.module_from_spec(_ou_spec)
	sys.modules[f"{_pkg_name}.open_url"] = open_url
	_ou_spec.loader.exec_module(open_url)

	# Re-export common symbols for convenience.
	OpenUrlCommand = open_url.OpenUrlCommand
	match_openers = open_url.match_openers
	generate_urls = open_url.generate_urls
	merge_settings = open_url.merge_settings
	resolve_aliases = open_url.resolve_aliases
	remove_trailing_delimiters = open_url.remove_trailing_delimiters
	prepend_scheme = open_url.prepend_scheme
	settings_keys = open_url.settings_keys
	strip_file_scheme = open_url.strip_file_scheme
	find_loc_sep = open_url.find_loc_sep
	parse_file_location = open_url.parse_file_location

	# ---- MockView (subset of sublime.View used by command code) ----

	class MockView:
		def __init__(self, text="", cursor_pos=0):
			"""Initialize."""
			self.text = text
			self._selections = [_MockRegion(cursor_pos)]
			self._file_name = None
			self._window = None

		def set_cursor(self, pos):
			"""Move the single mock cursor to ``pos``."""
			self._selections = [_MockRegion(pos)]

		def set_selection(self, a, b):
			"""Replace the selections with a single (a, b) range."""
			self._selections = [_MockRegion(a, b)]

		def sel(self):
			"""Return the current list of selection regions."""
			return self._selections

		def substr(self, arg):
			"""Return the text inside a region or the char at a position."""
			if isinstance(arg, _MockRegion):
				return self.text[arg.begin() : arg.end()]
			pos = int(arg)
			if 0 <= pos < len(self.text):
				return self.text[pos]
			return ""

		def match_selector(self, pos, selector):
			"""Prefix-match ``selector`` (comma = or) against the scope set via ``self.scopes``."""
			scope = getattr(self, "scopes", {}).get(pos, "")
			return any(a == sel or a.startswith(sel + ".") for sel in (x.strip() for x in selector.split(",")) if sel for a in scope.split())

		def size(self):
			"""Return the total length of the buffer."""
			return len(self.text)

		def classify(self, pos):
			"""Return CLASS_LINE_START / CLASS_LINE_END flags for ``pos``."""
			flags = 0
			if pos == 0 or (pos > 0 and self.text[pos - 1] == "\n"):
				flags |= _mock_sublime.CLASS_LINE_START
			if pos >= len(self.text) or self.text[pos] == "\n":
				flags |= _mock_sublime.CLASS_LINE_END
			return flags

		def file_name(self):
			"""Return the mock view's file name (or None if unsaved)."""
			return self._file_name

		def window(self):
			"""Return the mock view's parent window."""
			return self._window

		def rowcol(self, pos):
			"""Convert a byte offset to (row, col)."""
			before = self.text[:pos]
			row = before.count("\n")
			last_nl = before.rfind("\n")
			col = pos - last_nl - 1 if last_nl != -1 else pos
			return (row, col)

		def line(self, pos):
			"""Return the region of the line containing ``pos``."""
			start = self.text.rfind("\n", 0, pos)
			start = 0 if start == -1 else start + 1
			end = self.text.find("\n", pos)
			end = len(self.text) if end == -1 else end
			return _MockRegion(start, end)

		def settings(self):
			"""Return a stub view-settings object."""
			class _S:
				def get(self, key, default=None):
					"""Return the value for ``key`` or ``default`` if absent."""
					return default

			return _S()

	class MockWindow:
		def __init__(self, project_data=None):
			"""Initialize."""
			self._project_data = project_data

		def project_data(self):
			"""Return the mock window's project_data dict (or None)."""
			return self._project_data

		def set_project_data(self, data):
			"""Replace the mock window's project_data dict."""
			self._project_data = data

	# ---- YAML test cases (optional; tests degrade gracefully if pyyaml absent) ----
	_CASES = {}
	try:
		import yaml as _yaml

		_cases_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "test_cases.yaml")
		if os.path.exists(_cases_path):
			with open(_cases_path) as _f:
				_CASES = _yaml.safe_load(_f) or {}
	except ImportError:
		pass

	# =====================================================================
	# Settings, openers, paths, args
	# =====================================================================

	class TestMergeSettings(unittest.TestCase):
		"""merge_settings(): User defaults merged; project overrides win; tolerate missing project data."""

		def _stub_load(self, data):
			"""Return a fake ``load_settings`` factory backed by ``data``."""
			return lambda name: _MockSettings(data)

		def test_user_settings_only_no_project(self):
			"""User settings only no project."""
			data = {"delimiters": "abc", "trailing_delimiters": "xyz"}
			keys = ["delimiters", "trailing_delimiters"]
			saved = _mock_sublime.load_settings
			_mock_sublime.load_settings = self._stub_load(data)
			try:
				result = merge_settings(MockWindow(project_data=None), keys)
				self.assertEqual(result["delimiters"], "abc")
				self.assertEqual(result["trailing_delimiters"], "xyz")
			finally:
				_mock_sublime.load_settings = saved

		def test_project_overrides_user(self):
			"""Project overrides user."""
			data = {"delimiters": "abc", "trailing_delimiters": "xyz"}
			keys = ["delimiters", "trailing_delimiters"]
			saved = _mock_sublime.load_settings
			_mock_sublime.load_settings = self._stub_load(data)
			try:
				window = MockWindow(project_data={"settings": {"open_url": {"delimiters": "PROJ"}}})
				result = merge_settings(window, keys)
				self.assertEqual(result["delimiters"], "PROJ")
				self.assertEqual(result["trailing_delimiters"], "xyz")  # not overridden
			finally:
				_mock_sublime.load_settings = saved

		def test_project_data_without_open_url_key_is_safe(self):
			"""Project data without open url key is safe."""
			data = {"delimiters": "abc"}
			keys = ["delimiters"]
			saved = _mock_sublime.load_settings
			_mock_sublime.load_settings = self._stub_load(data)
			try:
				window = MockWindow(project_data={"settings": {}})
				result = merge_settings(window, keys)
				self.assertEqual(result["delimiters"], "abc")
			finally:
				_mock_sublime.load_settings = saved

		def test_missing_keys_become_none(self):
			"""Missing keys become none."""
			data = {}
			keys = ["delimiters"]
			saved = _mock_sublime.load_settings
			_mock_sublime.load_settings = self._stub_load(data)
			try:
				result = merge_settings(MockWindow(project_data=None), keys)
				self.assertIsNone(result["delimiters"])
			finally:
				_mock_sublime.load_settings = saved

	class TestMatchOpeners(unittest.TestCase):
		"""match_openers(): pattern AND os filters; absent fields = wildcard."""

		def test_no_filters_all_match(self):
			"""No filters all match."""
			openers = [{"label": "a"}, {"label": "b"}]
			self.assertEqual(match_openers(openers, "anything.txt"), openers)

		def test_os_filter_keeps_current_platform(self):
			"""Os filter keeps current platform."""
			saved = _mock_sublime.platform
			_mock_sublime.platform = lambda: "osx"
			try:
				openers = [
					{"label": "a", "os": "osx"},
					{"label": "b", "os": "windows"},
					{"label": "c", "os": "linux"},
				]
				result = match_openers(openers, "x")
				self.assertEqual([o["label"] for o in result], ["a"])
			finally:
				_mock_sublime.platform = saved

		def test_pattern_filter(self):
			"""Pattern filter."""
			openers = [
				{"label": "py only", "pattern": r"\.py$"},
				{"label": "any"},
			]
			result = match_openers(openers, "main.py")
			self.assertEqual([o["label"] for o in result], ["py only", "any"])
			result = match_openers(openers, "main.txt")
			self.assertEqual([o["label"] for o in result], ["any"])

		def test_pattern_and_os_both_required(self):
			"""Pattern and os both required."""
			saved = _mock_sublime.platform
			_mock_sublime.platform = lambda: "osx"
			try:
				openers = [{"label": "x", "pattern": r"\.py$", "os": "windows"}]
				self.assertEqual(match_openers(openers, "main.py"), [])
			finally:
				_mock_sublime.platform = saved

	class TestGenerateUrls(unittest.TestCase):
		"""generate_urls(): combinatorial expansion search_paths × prefixes × suffixes; preserves originals."""

		def test_includes_bare_input(self):
			"""Includes bare input."""
			urls = generate_urls("file", [], [], [], "")
			self.assertIn("file", urls)

		def test_search_paths_prefix_combinations(self):
			"""Search paths prefix combinations."""
			urls = generate_urls("foo", ["src", "lib"], [], [], "")
			self.assertIn("foo", urls)
			self.assertIn(os.path.join("src", "foo"), urls)
			self.assertIn(os.path.join("lib", "foo"), urls)

		def test_suffix_appended(self):
			"""Suffix appended."""
			urls = generate_urls("foo", [], [], [".js"], "")
			self.assertIn("foo", urls)
			self.assertIn("foo.js", urls)

		def test_prefix_prepended_to_basename(self):
			"""Prefix prepended to basename."""
			urls = generate_urls("foo", [], ["_"], [], "")
			self.assertIn("foo", urls)
			self.assertIn("_foo", urls)

		def test_full_combinatorial(self):
			"""Full combinatorial."""
			urls = generate_urls("name", ["src"], ["_"], [".js"], "")
			# "" + "" + "" → name
			self.assertIn("name", urls)
			# "src/" prefix
			self.assertIn(os.path.join("src", "name"), urls)
			self.assertIn(os.path.join("src", "_name"), urls)
			self.assertIn(os.path.join("src", "name.js"), urls)
			self.assertIn(os.path.join("src", "_name.js"), urls)

		def test_trailing_delimiter_alt(self):
			# "foo." with trailing delimiter "." → also tries "foo"
			"""Trailing delimiter alt."""
			urls = generate_urls("foo.", [], [], [], ".")
			self.assertIn("foo.", urls)
			self.assertIn("foo", urls)

	class TestPrepareArgs(unittest.TestCase):
		"""prepare_args_and_run(): cwd substitution + commands string/array branches.

		Stub run_subprocess to capture args/kwargs without spawning processes.
		"""

		def _make_cmd(self, project_path=None, file_path=None):
			"""Construct an OpenUrlCommand wired to mocks for capturing calls."""
			view = MockView()
			view._window = MockWindow(project_data=None)
			cmd = OpenUrlCommand(view)
			cmd.config = dict(_DEFAULT_SETTINGS)
			cmd.project_path = lambda: project_path
			cmd.file_path = lambda: file_path
			captured = {}

			def fake_run(args, kwargs):
				"""Capture (args, kwargs) instead of actually running a subprocess."""
				captured["args"] = args
				captured["kwargs"] = kwargs

			cmd.run_subprocess = fake_run
			return cmd, captured

		def test_array_commands_appends_path(self):
			"""Array commands appends path."""
			cmd, captured = self._make_cmd()
			cmd.prepare_args_and_run({"commands": ["open", "-R"]}, "/tmp/x")
			self.assertEqual(captured["args"], ["open", "-R", "/tmp/x"])

		def test_array_commands_url_substitution(self):
			"""Array commands url substitution."""
			cmd, captured = self._make_cmd()
			cmd.prepare_args_and_run({"commands": ["echo", "$url"]}, "/tmp/x")
			self.assertEqual(captured["args"], ["echo", "/tmp/x"])

		def test_string_commands_sets_shell(self):
			"""String commands sets shell."""
			cmd, captured = self._make_cmd()
			cmd.prepare_args_and_run({"commands": "echo"}, "/tmp/x")
			self.assertEqual(captured["args"], "echo /tmp/x")
			self.assertTrue(captured["kwargs"]["shell"])

		def test_string_commands_url_substitution(self):
			"""String commands url substitution."""
			cmd, captured = self._make_cmd()
			cmd.prepare_args_and_run({"commands": "printf '$url' | pbcopy"}, "/tmp/x")
			self.assertEqual(captured["args"], "printf '/tmp/x' | pbcopy")
			self.assertTrue(captured["kwargs"]["shell"])

		def test_cwd_project_root_substituted(self):
			"""Cwd project root substituted."""
			cmd, captured = self._make_cmd(project_path="/proj")
			cmd.prepare_args_and_run(
				{"commands": ["echo"], "kwargs": {"cwd": "project_root"}},
				"/tmp/x",
			)
			self.assertEqual(captured["kwargs"]["cwd"], "/proj")

		def test_cwd_current_file_substituted(self):
			"""Cwd current file substituted."""
			cmd, captured = self._make_cmd(file_path="/cur")
			cmd.prepare_args_and_run(
				{"commands": ["echo"], "kwargs": {"cwd": "current_file"}},
				"/tmp/x",
			)
			self.assertEqual(captured["kwargs"]["cwd"], "/cur")

		def test_cwd_literal_passes_through(self):
			"""Cwd literal passes through."""
			cmd, captured = self._make_cmd()
			cmd.prepare_args_and_run(
				{"commands": ["echo"], "kwargs": {"cwd": "/abs/dir"}},
				"/tmp/x",
			)
			self.assertEqual(captured["kwargs"]["cwd"], "/abs/dir")

	class TestRemoveTrailingDelimiters(unittest.TestCase):
		def test_strips_recursively(self):
			"""Strips recursively."""
			self.assertEqual(remove_trailing_delimiters("foo.;:", ";.:"), "foo")

		def test_no_match_returns_input(self):
			"""No match returns input."""
			self.assertEqual(remove_trailing_delimiters("foo", ";.:"), "foo")

		def test_empty_delimiters_passthru(self):
			"""Empty delimiters passthru."""
			self.assertEqual(remove_trailing_delimiters("foo.", ""), "foo.")

	class TestResolveAliases(unittest.TestCase):
		def test_alias_substitution(self):
			"""Alias substitution."""
			self.assertEqual(resolve_aliases("@db/user.py", {"@db": "src/db"}), "src/db/user.py")

		def test_no_aliases_passthru(self):
			"""No aliases passthru."""
			self.assertEqual(resolve_aliases("foo", {}), "foo")

	class TestPrependScheme(unittest.TestCase):
		def test_adds_http_when_no_scheme(self):
			"""Adds http when no scheme."""
			self.assertEqual(prepend_scheme("example.com"), "http://example.com")

		def test_preserves_existing_scheme(self):
			"""Preserves existing scheme."""
			self.assertEqual(prepend_scheme("https://example.com"), "https://example.com")

	# =====================================================================
	# Deep-link parsing, file-scheme stripping, line-start scan
	# =====================================================================

	class TestFindLocSep(unittest.TestCase):
		def test_line_number_basic(self):
			"""Line number basic."""
			self.assertEqual(find_loc_sep("file.py:42"), 7)

		def test_line_number_path(self):
			"""Line number path."""
			self.assertEqual(find_loc_sep("src/utils.py:15"), 12)

		def test_line_number_absolute_path(self):
			"""Line number absolute path."""
			self.assertEqual(find_loc_sep("/home/user/file.py:99"), 18)

		def test_quoted_search_string(self):
			"""Quoted search string."""
			self.assertEqual(find_loc_sep('file.py:"search text"'), 7)

		def test_regex_location(self):
			"""Regex location."""
			self.assertEqual(find_loc_sep("file.py:/pattern/"), 7)

		def test_no_separator(self):
			"""No separator."""
			self.assertEqual(find_loc_sep("file.py"), -1)

		def test_empty_string(self):
			"""Empty string."""
			self.assertEqual(find_loc_sep(""), -1)

		def test_colon_at_end(self):
			"""Colon at end."""
			self.assertEqual(find_loc_sep("file:"), -1)

		def test_colon_followed_by_letter(self):
			"""Colon followed by letter."""
			self.assertEqual(find_loc_sep("file:xyz"), -1)

		def test_http_url_not_matched(self):
			"""Http url not matched."""
			self.assertEqual(find_loc_sep("http://example.com"), -1)

		def test_https_url_not_matched(self):
			"""Https url not matched."""
			self.assertEqual(find_loc_sep("https://example.com/path"), -1)

		def test_colon_double_slash_not_matched(self):
			"""Colon double slash not matched."""
			self.assertEqual(find_loc_sep("file.py://something"), -1)

		def test_line_number_only_finds_line(self):
			"""Line number only finds line."""
			self.assertEqual(find_loc_sep("file.py:100", line_number_only=True), 7)

		def test_line_number_only_skips_search(self):
			"""Line number only skips search."""
			self.assertEqual(find_loc_sep('file.py:"text"', line_number_only=True), -1)

		def test_line_number_only_skips_regex(self):
			"""Line number only skips regex."""
			self.assertEqual(find_loc_sep("file.py:/pat/", line_number_only=True), -1)

		def test_returns_last_valid_colon(self):
			"""Returns last valid colon."""
			self.assertEqual(find_loc_sep("a:b:42"), 3)

		# A ':' inside a regex/search body must not win the backward scan — the
		# suffix has to be a *complete* location, not merely start like one.
		def test_regex_body_ending_in_colon(self):
			"""A trailing ':' inside the regex (python def/if) is not a separator."""
			self.assertEqual(find_loc_sep(r"f.py:1:/^def foo\(x\):/"), 6)

		def test_regex_body_containing_colon(self):
			"""A ':' mid-regex (yaml key) is not a separator."""
			self.assertEqual(find_loc_sep("f.md:1:/^key: value/"), 6)

		def test_regex_body_containing_colon_digits(self):
			"""A ':42' inside the regex body is not a separator."""
			self.assertEqual(find_loc_sep("f.md:1:/^foo:42/"), 6)

		def test_search_body_containing_colon(self):
			"""A ':' inside quoted search text is not a separator."""
			self.assertEqual(find_loc_sep('f.md:1:"foo: bar"'), 6)

		def test_unterminated_regex_is_not_a_suffix(self):
			"""An unclosed '/regex' is not a valid suffix."""
			self.assertEqual(find_loc_sep("f.md:/^foo"), -1)

		def test_unterminated_search_is_not_a_suffix(self):
			"""An unclosed '\"text' is not a valid suffix."""
			self.assertEqual(find_loc_sep('f.md:"foo'), -1)

		def test_range_form_is_a_suffix(self):
			"""The N-M range form is still recognized."""
			self.assertEqual(find_loc_sep("f.md:120-180"), 4)

		def test_trailing_garbage_after_digits_is_not_a_suffix(self):
			"""Digits followed by non-digits are not a line number."""
			self.assertEqual(find_loc_sep("f.md:42abc"), -1)

		def test_yaml_cases(self):
			"""Yaml cases."""
			for c in _CASES.get("loc_sep_cases", []):
				with self.subTest(c["label"]):
					self.assertEqual(
						find_loc_sep(c["text"], line_number_only=c.get("line_number_only", False)),
						c["expected"],
					)

	class TestParseFileLocation(unittest.TestCase):
		def test_plain_filename(self):
			"""Plain filename."""
			path, loc = parse_file_location("file.py")
			self.assertEqual(path, "file.py")
			self.assertIsNone(loc)

		def test_path_no_location(self):
			"""Path no location."""
			path, loc = parse_file_location("src/module/file.py")
			self.assertEqual(path, "src/module/file.py")
			self.assertIsNone(loc)

		def test_line_number(self):
			"""Line number."""
			path, loc = parse_file_location("file.py:42")
			self.assertEqual(path, "file.py")
			self.assertEqual(loc, {"type": "line", "value": 42})

		def test_line_number_no_extension(self):
			"""Line number no extension."""
			path, loc = parse_file_location("Makefile:5")
			self.assertEqual(path, "Makefile")
			self.assertEqual(loc, {"type": "line", "value": 5})

		def test_line_number_absolute_path(self):
			"""Line number absolute path."""
			path, loc = parse_file_location("/home/user/notes.txt:7")
			self.assertEqual(path, "/home/user/notes.txt")
			self.assertEqual(loc, {"type": "line", "value": 7})

		def test_search_string(self):
			"""Search string."""
			path, loc = parse_file_location('file.py:"hello world"')
			self.assertEqual(path, "file.py")
			self.assertEqual(loc, {"type": "search", "value": "hello world", "line": None})

		def test_regex_location(self):
			"""Regex location."""
			path, loc = parse_file_location("file.py:/def foo/")
			self.assertEqual(path, "file.py")
			self.assertEqual(loc, {"type": "regex", "value": "def foo", "line": None})

		def test_combined_line_plus_regex(self):
			"""Combined line plus regex."""
			path, loc = parse_file_location("file.py:11:/^\\s*http/")
			self.assertEqual(path, "file.py")
			self.assertEqual(loc, {"type": "regex", "value": r"^\s*http", "line": 11})

		def test_range_simple(self):
			"""Range simple."""
			path, loc = parse_file_location("file.txt:123-320")
			self.assertEqual(path, "file.txt")
			self.assertEqual(loc, {"type": "range", "start": 123, "end": 320})

		def test_range_same_start_end(self):
			"""Range same start end."""
			path, loc = parse_file_location("file.txt:5-5")
			self.assertEqual(path, "file.txt")
			self.assertEqual(loc, {"type": "range", "start": 5, "end": 5})

		def test_range_with_absolute_path(self):
			"""Range with absolute path."""
			path, loc = parse_file_location("/Users/me/notes.txt:10-25")
			self.assertEqual(path, "/Users/me/notes.txt")
			self.assertEqual(loc, {"type": "range", "start": 10, "end": 25})

		def test_range_does_not_match_url_port_minus(self):
			# ":8080-foo" — second token isn't a digit, falls through
			"""Range does not match url port minus."""
			path, loc = parse_file_location("foo:8080-bar")
			self.assertEqual(path, "foo:8080-bar")
			self.assertIsNone(loc)

		def test_combined_line_plus_search(self):
			"""Combined line plus search."""
			path, loc = parse_file_location('file.py:11:"hello"')
			self.assertEqual(path, "file.py")
			self.assertEqual(loc, {"type": "search", "value": "hello", "line": 11})

		def test_legacy_line_only_form_unchanged(self):
			"""Legacy line only form unchanged."""
			path, loc = parse_file_location("file.py:42")
			self.assertEqual(path, "file.py")
			self.assertEqual(loc, {"type": "line", "value": 42})

		def test_https_url_not_split(self):
			"""Https url not split."""
			path, loc = parse_file_location("https://example.com/path")
			self.assertEqual(path, "https://example.com/path")
			self.assertIsNone(loc)

		def test_quoted_path_with_line_number(self):
			"""Quoted path with line number."""
			path, loc = parse_file_location('"file with spaces.py":10')
			self.assertEqual(path, "file with spaces.py")
			self.assertEqual(loc, {"type": "line", "value": 10})

		def test_every_enclosing_pair_stripped_from_path(self):
			"""Any enclosing pair (not just quotes) is stripped off the path part."""
			for open_ch, close_ch in open_url.ENCLOSING_PAIRS:
				with self.subTest(pair=open_ch + close_ch):
					path, loc = parse_file_location(open_ch + "file with spaces.py" + close_ch + ":10")
					self.assertEqual(path, "file with spaces.py")
					self.assertEqual(loc, {"type": "line", "value": 10})

		def test_malformed_returns_original(self):
			"""Malformed returns original."""
			path, loc = parse_file_location("file.py:xyz")
			self.assertEqual(path, "file.py:xyz")
			self.assertIsNone(loc)

		def test_line_number_only_skips_search(self):
			"""Line number only skips search."""
			path, loc = parse_file_location('file.py:"text"', line_number_only=True)
			# No valid sep when restricted to digits → returned unchanged
			self.assertEqual(path, 'file.py:"text"')
			self.assertIsNone(loc)

		def test_yaml_cases(self):
			"""Yaml cases."""
			for c in _CASES.get("parse_cases", []):
				with self.subTest(c["label"]):
					path, loc = parse_file_location(c["input"])
					self.assertEqual(path, c["path"])
					if "loc_type" in c:
						self.assertIsNotNone(loc)
						self.assertEqual(loc["type"], c["loc_type"])
						self.assertEqual(loc["value"], c["loc_value"])
					else:
						self.assertIsNone(loc)

	class TestStripFileScheme(unittest.TestCase):
		def test_no_scheme_unchanged(self):
			"""No scheme unchanged."""
			self.assertEqual(strip_file_scheme("~/foo/bar"), "~/foo/bar")

		def test_empty_string(self):
			"""Empty string."""
			self.assertEqual(strip_file_scheme(""), "")

		def test_tilde_path(self):
			"""Tilde path."""
			self.assertEqual(strip_file_scheme("file://~/.kiro/agents/coder.md"), "~/.kiro/agents/coder.md")

		def test_absolute_three_slashes(self):
			"""Absolute three slashes."""
			self.assertEqual(strip_file_scheme("file:///Users/me/x.txt"), "/Users/me/x.txt")

		def test_localhost(self):
			"""Localhost."""
			self.assertEqual(strip_file_scheme("file://localhost/Users/me/x.txt"), "/Users/me/x.txt")

		def test_relative(self):
			"""Relative."""
			self.assertEqual(strip_file_scheme("file://relative/path"), "relative/path")

		def test_uppercase_scheme(self):
			"""Uppercase scheme."""
			self.assertEqual(strip_file_scheme("FILE://~/x"), "~/x")

		def test_percent_encoded(self):
			"""Percent encoded."""
			self.assertEqual(strip_file_scheme("file:///Users/me/hello%20world.txt"), "/Users/me/hello world.txt")

		def test_http_unchanged(self):
			"""Http unchanged."""
			self.assertEqual(strip_file_scheme("http://example.com"), "http://example.com")

	class TestIsResolvable(unittest.TestCase):
		def setUp(self):
			"""unittest setUp hook."""
			view = MockView("")
			view._window = MockWindow(project_data=None)
			self.cmd = OpenUrlCommand(view)
			self.cmd.config = dict(_DEFAULT_SETTINGS)

		def test_https_url(self):
			"""Https url."""
			self.assertTrue(self.cmd._is_resolvable("https://example.com"))

		def test_http_url(self):
			"""Http url."""
			self.assertTrue(self.cmd._is_resolvable("http://example.com/path"))

		def test_url_with_path(self):
			"""Url with path."""
			self.assertTrue(self.cmd._is_resolvable("https://claude.ai/chat/abc-123"))

		def test_bare_domain(self):
			"""Bare domain."""
			self.assertTrue(self.cmd._is_resolvable("google.com"))

		def test_domain_with_path(self):
			"""Domain with path."""
			self.assertTrue(self.cmd._is_resolvable("coad.net/noah"))

		def test_empty_string(self):
			"""Empty string."""
			self.assertFalse(self.cmd._is_resolvable(""))

		def test_none(self):
			"""None."""
			self.assertFalse(self.cmd._is_resolvable(None))

		def test_plain_word(self):
			"""Plain word."""
			self.assertFalse(self.cmd._is_resolvable("hello"))

		def test_label_with_comma(self):
			"""Label with comma."""
			self.assertFalse(self.cmd._is_resolvable("Analysis,"))

		def test_existing_file(self):
			"""Existing file."""
			self.assertTrue(self.cmd._is_resolvable(os.path.abspath(__file__)))

		def test_nonexistent_path(self):
			"""Nonexistent path."""
			self.assertFalse(self.cmd._is_resolvable("/nonexistent/path/file.zzznottld"))

		def test_file_uri_to_existing_file(self):
			"""File uri to existing file."""
			uri = "file://" + os.path.abspath(__file__)
			self.assertTrue(self.cmd._is_resolvable(uri))

		def test_file_uri_nonexistent(self):
			"""File uri nonexistent."""
			self.assertFalse(self.cmd._is_resolvable("file:///nonexistent/path/x.zzznottld"))

	class TestClipboardPrefill(unittest.TestCase):
		def _prefill(self, clip):
			"""clipboard_prefill() with the clipboard set to ``clip``."""
			view = MockView("")
			view._window = MockWindow(project_data=None)
			cmd = OpenUrlCommand(view)
			cmd.config = dict(_DEFAULT_SETTINGS)
			orig = _mock_sublime.get_clipboard
			_mock_sublime.get_clipboard = lambda size_limit=None: clip
			try:
				return cmd.clipboard_prefill()
			finally:
				_mock_sublime.get_clipboard = orig

		def test_url(self):
			"""Url."""
			self.assertEqual(self._prefill("https://example.com/path"), "https://example.com/path")

		def test_bare_domain(self):
			"""Bare domain."""
			self.assertEqual(self._prefill("google.com"), "google.com")

		def test_home_relative_path(self):
			"""Home relative path."""
			self.assertEqual(self._prefill("~/txt/aws/notes.md"), "~/txt/aws/notes.md")

		def test_home_relative_path_with_deep_link(self):
			"""Home relative path with deep link."""
			self.assertEqual(self._prefill("~/txt/aws/notes.md:85"), "~/txt/aws/notes.md:85")

		def test_existing_file_with_deep_link(self):
			"""Existing file with deep link."""
			clip = os.path.abspath(__file__) + ":85"
			self.assertEqual(self._prefill(clip), clip)

		def test_relative_path(self):
			"""Relative path."""
			self.assertEqual(self._prefill("./src/app.js"), "./src/app.js")

		def test_absolute_nonexistent_path(self):
			"""Absolute nonexistent path."""
			self.assertEqual(self._prefill("/tmp/not/yet/here.txt"), "/tmp/not/yet/here.txt")

		def test_windows_drive_path(self):
			"""Windows drive path."""
			self.assertEqual(self._prefill(r"C:\Users\me\notes.txt"), r"C:\Users\me\notes.txt")

		def test_whitespace_stripped(self):
			"""Whitespace stripped."""
			self.assertEqual(self._prefill("  ~/txt/notes.md \n"), "~/txt/notes.md")

		def test_enclosing_pair_stripped(self):
			"""Enclosing pair stripped."""
			self.assertEqual(self._prefill('"~/my docs/notes.md"'), "~/my docs/notes.md")

		def test_file_uri(self):
			"""File uri."""
			path = os.path.abspath(__file__)
			self.assertEqual(self._prefill("file://" + path), path)

		def test_existing_path_with_spaces(self):
			"""Existing path with spaces."""
			with tempfile.TemporaryDirectory() as d:
				path = os.path.join(d, "my notes.txt")
				with open(path, "w") as f:
					f.write("x")
				self.assertEqual(self._prefill(path), path)

		def test_prose_ignored(self):
			"""Prose ignored."""
			self.assertEqual(self._prefill("some copied sentence of text"), "")

		def test_plain_word_ignored(self):
			"""Plain word ignored."""
			self.assertEqual(self._prefill("hello"), "")

		def test_bare_filename_ignored(self):
			"""Bare filename ignored."""
			self.assertEqual(self._prefill("notes.zzznottld"), "")

		def test_multiline_ignored(self):
			"""Multiline ignored."""
			self.assertEqual(self._prefill("~/a/b.md\n~/c/d.md"), "")

		def test_empty_clipboard(self):
			"""Empty clipboard."""
			self.assertEqual(self._prefill(""), "")

		def test_none_clipboard(self):
			"""None clipboard."""
			self.assertEqual(self._prefill(None), "")

	class TestLooksLikePath(unittest.TestCase):
		def test_pathish_forms(self):
			"""Pathish forms."""
			for text in ["~/a/b", "~user/a", "./a", "../a", "/a/b", r"C:\a", "s3://bucket/key", "coad.net/noah"]:
				self.assertTrue(open_url.looks_like_path(text), text)

		def test_non_pathish_forms(self):
			"""Non pathish forms."""
			for text in ["", "   ", "hello", "notes.zzznottld", "a sentence with ~/a/b in it", "~notilde"]:
				self.assertFalse(open_url.looks_like_path(text), text)

	class TestScanLineForUrl(unittest.TestCase):
		def _scan(self, text, col=0):
			"""Helper that calls ``_scan_line_for_url`` at the given column."""
			view = MockView(text)
			view._window = MockWindow(project_data=None)
			view.set_cursor(col)
			cmd = OpenUrlCommand(view)
			cmd.config = dict(_DEFAULT_SETTINGS)
			return cmd._scan_line_for_url(col)

		def test_url_after_label(self):
			"""Url after label."""
			self.assertEqual(
				self._scan("Dream Analysis, https://claude.ai/chat/abc"),
				"https://claude.ai/chat/abc",
			)

		def test_url_only(self):
			"""Url only."""
			self.assertEqual(self._scan("https://example.com/path"), "https://example.com/path")

		def test_no_url_returns_none(self):
			"""No url returns none."""
			self.assertIsNone(self._scan("just some words no url here"))

		def test_url_in_comment(self):
			"""Url in comment."""
			self.assertEqual(self._scan("# see https://example.com for docs"), "https://example.com")

		def test_bare_domain_after_text(self):
			"""Bare domain after text."""
			self.assertEqual(self._scan("visit google.com today"), "google.com")

		def test_url_mid_line(self):
			"""Url mid line."""
			self.assertEqual(self._scan("label: https://example.com more text"), "https://example.com")

		def test_scan_from_mid_line_skips_earlier(self):
			"""Scan from mid line skips earlier."""
			text = "https://first.com word https://second.com"
			self.assertEqual(self._scan(text, col=18), "https://second.com")

		def test_empty_line(self):
			"""Empty line."""
			self.assertIsNone(self._scan(""))

		def test_yaml_cases(self):
			"""Yaml cases."""
			for c in _CASES.get("scan_line_cases", []):
				with self.subTest(c["label"]):
					self.assertEqual(self._scan(c["text"], c.get("col", 0)), c["expected"])

	class TestListLeadIn(unittest.TestCase):
		"""is_list_lead_in(): a cursor in a bullet's indent/marker counts as line-start."""

		def test_lead_in_forms(self):
			"""Indent, bullets, numbers, and blockquote marks are all lead-in."""
			for text in ["", "   ", "- ", "-", "    - ", "* ", "+ ", "1. ", "12)", "> ", "> - ", "\t\t- "]:
				self.assertTrue(open_url.is_list_lead_in(text), repr(text))

		def test_content_is_not_lead_in(self):
			"""Anything past the marker means there's a token under the cursor."""
			for text in ["- [Lea", "1. [a](", "see ", "- a ", "#", "-- "]:
				self.assertFalse(open_url.is_list_lead_in(text), repr(text))

	# =====================================================================
	# find_selection, selection, sibling commands
	# =====================================================================

	def _expand(text, cursor=None, selection=None):
		"""find_selection() result text-stripped — used by table-driven cases."""
		view = MockView(text)
		view._window = MockWindow(project_data=None)
		if selection is not None:
			view.set_selection(*selection)
		else:
			view.set_cursor(cursor or 0)
		cmd = OpenUrlCommand(view)
		cmd.config = dict(_DEFAULT_SETTINGS)
		return view.substr(cmd.find_selection()).strip()

	def _expand_scoped(text, cursor, marks=(), scope_stop="punctuation.definition.comment"):
		"""find_selection() text with chars in ``marks`` (substrings of ``text``) scoped as comment markers."""
		view = MockView(text)
		view._window = MockWindow(project_data=None)
		view.scopes = {}
		for m in marks:
			i = text.index(m)
			view.scopes.update({p: "source.python comment.line punctuation.definition.comment.python" for p in range(i, i + len(m))})
		view.set_cursor(cursor)
		cmd = OpenUrlCommand(view)
		cmd.config = dict(_DEFAULT_SETTINGS, scope_stop=scope_stop)
		return view.substr(cmd.find_selection()).strip()

	class TestScopeStop(unittest.TestCase):
		"""scope_stop: a comment marker glued to a path isn't part of the token (#66)."""

		def test_hash_marker_glued_to_path(self):
			"""#~/notes.txt selects ~/notes.txt."""
			self.assertEqual(_expand_scoped("#~/no-such-file.txt", 5, ["#"]), "~/no-such-file.txt")

		def test_slash_marker_glued_to_relative_path(self):
			"""//src/app.js selects src/app.js."""
			self.assertEqual(_expand_scoped("x = 1 //src/app.js", 12, ["//"]), "src/app.js")

		def test_marker_glued_to_existing_absolute_path(self):
			"""#/abs/path keeps the path, drops the marker."""
			with tempfile.NamedTemporaryFile(suffix=".txt") as f:
				self.assertEqual(_expand_scoped("#" + f.name, 4, ["#"]), f.name)

		def test_full_token_wins_when_only_it_resolves(self):
			"""//etc/hosts: the POSIX double-slash path exists, the marker-less relative one doesn't."""
			with tempfile.NamedTemporaryFile(suffix=".txt") as f:
				text = "/" + f.name
				self.assertEqual(_expand_scoped(text, 5, ["//"]), text)

		def test_block_comment_markers_both_sides(self):
			"""/*~/a.txt*/ selects ~/a.txt."""
			self.assertEqual(_expand_scoped("/*~/no-such-a.txt*/", 6, ["/*", "*/"]), "~/no-such-a.txt")

		def test_cursor_on_marker_falls_back(self):
			"""Cursor between the slashes of // gets the whole token, not an empty one."""
			self.assertEqual(_expand_scoped("//src/app.js", 1, ["//"]), "//src/app.js")

		def test_unscoped_text_unchanged(self):
			"""Without a comment scope (markdown, plain text), //example.com stays whole."""
			self.assertEqual(_expand_scoped("see //example.com now", 8), "//example.com")

		def test_empty_setting_disables(self):
			"""scope_stop "" restores the old behavior."""
			self.assertEqual(_expand_scoped("#~/no-such-file.txt", 5, ["#"], scope_stop=""), "#~/no-such-file.txt")

		def test_comma_selector(self):
			"""Selector lists work, so users can add their own scopes."""
			self.assertEqual(_expand_scoped("#~/no-such-file.txt", 5, ["#"], scope_stop="string.quoted, punctuation.definition.comment"), "~/no-such-file.txt")

		def test_inside_enclosing_pair(self):
			"""The bare-token fallback inside an enclosing pair honors scope_stop too."""
			with tempfile.NamedTemporaryFile(suffix=".txt") as f:
				self.assertEqual(_expand_scoped("(#" + f.name + " prose)", 6, ["#"]), f.name)

	class TestFindSelection(unittest.TestCase):
		def test_http_url_full(self):
			"""Http url full."""
			self.assertEqual(_expand("http://example.com", 5), "http://example.com")

		def test_http_url_from_start(self):
			"""Http url from start."""
			self.assertEqual(_expand("http://example.com", 0), "http://example.com")

		def test_url_query_string_keeps_commas(self):
			"""A comma is a legal query-string char, so it must not truncate a URL (#61)."""
			url = "https://www.google.com/search?q=one,two"
			for col in (0, 10, 30, len(url)):
				with self.subTest(col=col):
					self.assertEqual(_expand(url, col), url)

		def test_comma_still_separates_non_urls(self):
			"""The comma exemption is URL-only — a comma-separated path list still splits."""
			self.assertEqual(_expand("notes.txt,other.txt", 2), "notes.txt")

		def test_url_drops_trailing_sentence_punctuation(self):
			"""Punctuation that ends the sentence, not the URL, is trimmed."""
			for text in ("see https://example.com.", "https://example.com, and more"):
				with self.subTest(text=text):
					self.assertEqual(_expand(text, 10), "https://example.com")

		def test_url_keeps_balanced_parens_but_not_a_wrapper(self):
			"""A '(' inside the URL is kept; a paren wrapping it is not."""
			wiki = "https://en.wikipedia.org/wiki/Foo_(bar)"
			self.assertEqual(_expand(wiki, 35), wiki)
			self.assertEqual(_expand("(https://example.com/x)", 5), "https://example.com/x")

		def test_two_urls_on_one_line_pick_the_one_under_the_cursor(self):
			"""Each URL is its own span, commas included."""
			line = "https://a.com/1,2 https://b.com/3,4"
			self.assertEqual(_expand(line, 5), "https://a.com/1,2")
			self.assertEqual(_expand(line, 25), "https://b.com/3,4")

		def test_https_url(self):
			"""Https url."""
			self.assertEqual(_expand("https://example.com", 5), "https://example.com")

		def test_url_in_sentence(self):
			"""Url in sentence."""
			self.assertEqual(_expand("visit http://example.com today", 12), "http://example.com")

		def test_url_in_parens(self):
			"""Url in parens."""
			self.assertEqual(_expand("(http://example.com)", 5), "http://example.com")

		def test_url_colon_slash_slash_preserved(self):
			"""Url colon slash slash preserved."""
			self.assertEqual(_expand("http://example.com", 0), "http://example.com")

		def test_simple_filename(self):
			"""Simple filename."""
			self.assertEqual(_expand("file.py", 3), "file.py")

		def test_filename_in_sentence(self):
			"""Filename in sentence."""
			self.assertEqual(_expand("edit file.py now", 7), "file.py")

		def test_tilde_path(self):
			"""Tilde path."""
			self.assertEqual(_expand("~/code/project/main.py", 5), "~/code/project/main.py")

		def test_absolute_unix_path(self):
			"""Absolute unix path."""
			self.assertEqual(_expand("/usr/local/bin/python", 5), "/usr/local/bin/python")

		def test_file_with_line_number(self):
			"""File with line number."""
			self.assertEqual(_expand("file.py:42", 3), "file.py:42")

		def test_path_with_line_number(self):
			"""Path with line number."""
			self.assertEqual(_expand("src/utils.py:100", 5), "src/utils.py:100")

		def test_cursor_on_line_number(self):
			"""Cursor on line number."""
			self.assertEqual(_expand("file.py:42", 8), "file.py:42")

		def test_file_with_regex_location(self):
			"""File with regex location."""
			self.assertEqual(_expand("file.py:/def foo/ next", 3), "file.py:/def foo/")

		def test_regex_with_spaces(self):
			"""Regex with spaces."""
			self.assertEqual(_expand("file.py:/hello world/", 3), "file.py:/hello world/")

		def test_regex_with_special_chars_inside(self):
			# Regression: ~/file.txt:/^\s*http/ — "*" is a default delimiter for
			# get_selection but find_selection's hardcoded terminator excludes it
			# so the whole deep-link token is captured.
			"""Regex with special chars inside."""
			text = "~/txt/my/cmd_imsg.txt:/^\\s*http/"
			self.assertEqual(_expand(text, 5), text)
			# cursor inside the regex part
			self.assertEqual(_expand(text, 25), text)

		def test_quoted_path_selects_contents(self):
			"""Quoted path selects contents."""
			text = '"file with spaces.txt"'
			self.assertEqual(_expand(text, 5), "file with spaces.txt")

		def test_quoted_path_with_line_number(self):
			"""Quoted path with line number."""
			text = '"file.py":42'
			self.assertEqual(_expand(text, 3), '"file.py":42')

		def test_single_quoted_path(self):
			"""Single quoted path."""
			self.assertEqual(_expand("'file with spaces.txt'", 5), "file with spaces.txt")

		def test_backtick_quoted_path(self):
			"""Backtick quoted path."""
			self.assertEqual(_expand("`file with spaces.txt`", 5), "file with spaces.txt")

		# A path with spaces wrapped in any enclosing pair — quotes or brackets — must
		# select whole from every cursor position inside it.
		_SPACEY_PATH = "~/OneDrive-amazon.com/Q CST - QCST-ALL/Customers/3M/onboarding"

		def test_every_enclosing_pair_grabs_spacey_path(self):
			"""Each pair in ENCLOSING_PAIRS wraps a spaced path that selects whole."""
			path = self._SPACEY_PATH
			for open_ch, close_ch in open_url.ENCLOSING_PAIRS:
				text = open_ch + path + close_ch
				for col in range(1, len(text)):
					with self.subTest(pair=open_ch + close_ch, col=col):
						self.assertEqual(_expand(text, col), path)

		def test_enclosing_pair_with_deep_link_suffix(self):
			"""A ':N' suffix after the closing delim stays attached, brackets and all."""
			for open_ch, close_ch in open_url.ENCLOSING_PAIRS:
				text = open_ch + "file with spaces.py" + close_ch + ":42"
				with self.subTest(pair=open_ch + close_ch):
					self.assertEqual(_expand(text, 5), text)

		def test_enclosing_pair_in_surrounding_prose(self):
			"""The wrapped path is found with prose on both sides."""
			path = self._SPACEY_PATH
			for open_ch, close_ch in open_url.ENCLOSING_PAIRS:
				text = "see " + open_ch + path + close_ch + " now"
				with self.subTest(pair=open_ch + close_ch):
					self.assertEqual(_expand(text, 4 + 1 + 30), path)

		def test_dollar_brace_var_path_not_split_by_braces(self):
			"""Regression guard: ${VAR}/path must stay whole, not expand to the brace pair."""
			for col in (2, 4, 7, 10):
				with self.subTest(col=col):
					self.assertEqual(_expand("${HOME}/Desktop", col), "${HOME}/Desktop")

		def test_dollar_brace_var_with_spacey_deep_link(self):
			"""${VAR} paths still match the deep-link span matcher (braces aren't a pair)."""
			for link in ("${HOME}/a.txt:/^foo bar/", '${HOME}/a.txt:3:"hello world"'):
				for col in (5, 18, len(link) - 1):
					with self.subTest(link=link, col=col):
						self.assertEqual(_expand(link, col), link)

		def test_dollar_brace_var_wrapped_in_pair(self):
			"""A ${VAR} path inside an enclosing pair still selects the path alone.

			The dir must not exist on any machine: once the wrapped text resolves, or
			the bare token under the cursor does, the prose-annotation fallback takes
			over and this stops testing the brace-isn't-a-pair rule.
			"""
			self.assertEqual(_expand("(${HOME}/zzznodir/my notes.txt)", 5), "${HOME}/zzznodir/my notes.txt")

		def test_closed_pair_before_cursor_is_not_enclosing(self):
			"""A markdown checkbox's '[ ]' must not pair with a later ']'."""
			self.assertEqual(_expand("- [ ] task [note] here", 7), "task")

		def test_unmatched_opener_falls_back_to_token_walk(self):
			"""An opener with no closer on the line leaves the plain walk in charge."""
			self.assertEqual(_expand("(notes.txt and more", 3), "notes.txt")

		def test_does_not_cross_newline_forward(self):
			"""Does not cross newline forward."""
			text = "line one\nhttp://example.com\nline three"
			self.assertEqual(_expand(text, 14), "http://example.com")

		def test_does_not_cross_newline_backward(self):
			"""Does not cross newline backward."""
			text = "line one\nhttp://example.com"
			self.assertEqual(_expand(text, 9), "http://example.com")

		def test_existing_selection_preserved(self):
			"""Existing selection preserved."""
			view = MockView("hello http://example.com world")
			view._window = MockWindow(project_data=None)
			view.set_selection(6, 24)
			cmd = OpenUrlCommand(view)
			cmd.config = dict(_DEFAULT_SETTINGS)
			self.assertEqual(view.substr(cmd.find_selection()).strip(), "http://example.com")

		def test_yaml_cases(self):
			"""Yaml cases."""
			for c in _CASES.get("selection_cases", []):
				with self.subTest(c["label"]):
					self.assertEqual(
						_expand(c["text"], cursor=c.get("cursor"), selection=c.get("selection")),
						c["expected"],
					)

		# Deep links whose regex/search body contains spaces and quotes: neither the
		# enclosing-quote branch nor the plain token walk can span those on its own.
		_SPACEY_LINK = 'stream.md:6:/^# 2026-08-05 "The Containment Brothers"/'

		def test_spacey_deep_link_selects_whole_token_from_any_cursor(self):
			"""Every cursor position inside a spaced/quoted deep link selects the whole link."""
			link = self._SPACEY_LINK
			for col in range(len(link) + 1):
				with self.subTest(col=col, char=link[col] if col < len(link) else "<eol>"):
					self.assertEqual(_expand(link, col), link)

		def test_spacey_deep_link_cursor_inside_quoted_words(self):
			"""Cursor inside the quoted part must not collapse to just the quoted text."""
			link = self._SPACEY_LINK
			self.assertEqual(_expand(link, 41), link)  # inside "Containment"

		def test_spacey_deep_link_in_surrounding_context(self):
			"""The link is found with prose, wrappers, or a second link around it."""
			link = self._SPACEY_LINK
			for label, text, col in (
				("prose before", "see " + link, 4 + 30),
				("prose after", link + " for context", 30),
				("backticks", "`" + link + "`", 1 + 30),
				("double quotes", '"' + link + '"', 1 + 30),
				("markdown link", "- [x](" + link + ")", 6 + 30),
				("second line", "first\n" + link, 6 + 30),
				("two links", link + " and " + link, len(link) + 5 + 30),
			):
				with self.subTest(label):
					self.assertEqual(_expand(text, col), link)

		def test_deep_link_with_trailing_colon_in_regex(self):
			"""A regex body ending in ':' (python def/if, yaml key) selects whole."""
			link = "/tmp/f.py:12:/^def foo\\(x\\):/"
			self.assertEqual(_expand(link, 20), link)

		def test_deep_link_search_form_with_space(self):
			"""The :LINE:"text" form with a space selects whole."""
			link = '/tmp/f.md:3:"hello world"'
			self.assertEqual(_expand(link, 18), link)

		def test_url_not_treated_as_deep_link_token(self):
			"""A web URL must not be captured by the deep-link span matcher."""
			self.assertEqual(_expand("http://example.com", 5), "http://example.com")

	class TestEnclosingPairEndToEnd(unittest.TestCase):
		"""A real path with spaces, wrapped in each pair, resolves through run()."""

		def setUp(self):
			"""Create a temp tree whose folder and file names contain spaces."""
			tmp = tempfile.TemporaryDirectory()
			self.addCleanup(tmp.cleanup)
			self.dir_path = os.path.join(tmp.name, "Q CST - ALL", "3M")
			os.makedirs(self.dir_path)
			self.file_path = os.path.join(self.dir_path, "notes with space.txt")
			with open(self.file_path, "w") as f:
				f.write("one\ntwo\n")

		def _dispatch(self, text, cursor):
			"""Run open_url over ``text`` and capture which action fired."""
			view = MockView(text)
			view._window = MockWindow(project_data=None)
			cmd = OpenUrlCommand(view)
			cmd.config = dict(_DEFAULT_SETTINGS)
			got = {}
			cmd.file_action = lambda p, m, u, location=None: got.update(kind="file", path=p, loc=location)
			cmd.folder_action = lambda p, m, u: got.update(kind="folder", path=p)
			cmd.other_action = lambda *a, **k: got.update(kind="other")
			cmd.open_tab = lambda u: got.update(kind="web", path=u)
			cmd.modify_or_search_action = lambda u: got.update(kind="search", path=u)
			view.set_cursor(cursor)
			cmd.run(None)
			return got

		def test_wrapped_folder_opens_as_folder(self):
			"""Each pair around a spaced folder path dispatches folder_action."""
			for open_ch, close_ch in open_url.ENCLOSING_PAIRS:
				with self.subTest(pair=open_ch + close_ch):
					got = self._dispatch(open_ch + self.dir_path + close_ch, 5)
					self.assertEqual(got.get("kind"), "folder")
					self.assertEqual(got.get("path"), self.dir_path)

		def test_wrapped_file_opens_as_file(self):
			"""Each pair around a spaced file path dispatches file_action."""
			for open_ch, close_ch in open_url.ENCLOSING_PAIRS:
				with self.subTest(pair=open_ch + close_ch):
					got = self._dispatch(open_ch + self.file_path + close_ch, 5)
					self.assertEqual(got.get("kind"), "file")
					self.assertEqual(got.get("path"), self.file_path)

		def test_wrapped_file_with_line_number_keeps_location(self):
			"""A ':N' after the closing delim still resolves to a line location."""
			for open_ch, close_ch in open_url.ENCLOSING_PAIRS:
				with self.subTest(pair=open_ch + close_ch):
					got = self._dispatch(open_ch + self.file_path + close_ch + ":2", 5)
					self.assertEqual(got.get("kind"), "file")
					self.assertEqual(got.get("path"), self.file_path)
					self.assertEqual(got.get("loc"), {"type": "line", "value": 2})

	class TestAnnotatedWrappedPath(unittest.TestCase):
		"""Quotes wrapping a path *and* prose: the path under the cursor wins.

		A note line like ``- "~/txt/notes.txt — reference for this prompt"`` puts the
		cursor inside an enclosing pair whose full contents resolve to nothing. When
		that happens the wrapper is ignored and the bare token under the cursor is
		used instead — but only when that token really resolves, so a genuine spaced
		path stays selected whole.
		"""

		def setUp(self):
			"""Create a temp file (no spaces) plus a spaced one for the negative case."""
			tmp = tempfile.TemporaryDirectory()
			self.addCleanup(tmp.cleanup)
			self.dir = tmp.name
			self.file_path = os.path.join(self.dir, "prj_wbr_weekly_customer_project_status.txt")
			with open(self.file_path, "w") as f:
				f.write("one\ntwo\nthree\n")
			self.spacey_path = os.path.join(self.dir, "notes with space.txt")
			with open(self.spacey_path, "w") as f:
				f.write("x\n")

		_NOTE = " — project notes / reference for this prompt"

		def _line(self, path, open_ch='"', close_ch='"'):
			"""Build a markdown-ish list item wrapping ``path`` plus a prose annotation."""
			return "  - " + open_ch + path + self._NOTE + close_ch

		def _dispatch(self, text, cursor):
			"""Run open_url over ``text`` and capture which action fired."""
			view = MockView(text)
			view._window = MockWindow(project_data=None)
			cmd = OpenUrlCommand(view)
			cmd.config = dict(_DEFAULT_SETTINGS)
			got = {}
			cmd.file_action = lambda p, m, u, location=None: got.update(kind="file", path=p, loc=location)
			cmd.folder_action = lambda p, m, u: got.update(kind="folder", path=p)
			cmd.other_action = lambda *a, **k: got.update(kind="other")
			cmd.open_tab = lambda u: got.update(kind="web", path=u)
			cmd.modify_or_search_action = lambda u: got.update(kind="search", path=u)
			view.set_cursor(cursor)
			cmd.run(None)
			return got

		def test_selects_path_not_whole_quoted_annotation(self):
			"""Cursor in the path part of an annotated quoted line selects just the path."""
			text = self._line(self.file_path)
			self.assertEqual(_expand(text, 21), self.file_path)

		def test_selects_path_from_every_column_inside_it(self):
			"""Any column within the path resolves to the path, wrapper and prose ignored."""
			text = self._line(self.file_path)
			path_start = text.index(self.file_path)
			for col in range(path_start, path_start + len(self.file_path) + 1):
				with self.subTest(col=col):
					self.assertEqual(_expand(text, col), self.file_path)

		def test_every_enclosing_pair(self):
			"""The fallback applies to all seven pairs, not just double quotes."""
			for open_ch, close_ch in open_url.ENCLOSING_PAIRS:
				with self.subTest(pair=open_ch + close_ch):
					text = self._line(self.file_path, open_ch, close_ch)
					self.assertEqual(_expand(text, 21), self.file_path)

		def test_opens_the_file(self):
			"""End to end: the annotated line dispatches file_action on the real file."""
			got = self._dispatch(self._line(self.file_path), 21)
			self.assertEqual(got.get("kind"), "file")
			self.assertEqual(got.get("path"), self.file_path)

		def test_deep_link_suffix_survives_the_fallback(self):
			"""A ':N' on the annotated path still opens at that line."""
			text = self._line(self.file_path + ":2")
			self.assertEqual(_expand(text, 21), self.file_path + ":2")
			got = self._dispatch(text, 21)
			self.assertEqual(got.get("kind"), "file")
			self.assertEqual(got.get("path"), self.file_path)
			self.assertEqual(got.get("loc"), {"type": "line", "value": 2})

		def test_url_in_annotated_quotes(self):
			"""An explicit scheme resolves the same way — no filesystem needed."""
			text = '  - "https://example.com/x?a=1' + self._NOTE + '"'
			self.assertEqual(_expand(text, 15), "https://example.com/x?a=1")

		def test_spaced_real_path_still_selects_whole(self):
			"""A wrapped path that does resolve keeps winning, spaces and all."""
			text = '"' + self.spacey_path + '"'
			self.assertEqual(_expand(text, 8), self.spacey_path)

		def test_nothing_resolvable_keeps_the_whole_wrapped_text(self):
			"""When neither the wrapper nor the bare token resolves, behavior is unchanged."""
			inner = os.path.join(self.dir, "does not exist.txt") + self._NOTE
			self.assertEqual(_expand('  - "' + inner + '"', 21), inner)

		def test_cursor_in_prose_keeps_the_whole_wrapped_text(self):
			"""Only a resolvable token under the cursor triggers the fallback."""
			text = self._line(self.file_path)
			col = text.index("reference")
			self.assertEqual(_expand(text, col), self.file_path + self._NOTE)

	class TestDelimiterConsistency(unittest.TestCase):
		"""The hardcoded delimiter set and the ``delimiters`` setting must not drift."""

		def test_every_pair_char_is_a_terminator(self):
			"""Both halves of every enclosing pair terminate a bare token."""
			for open_ch, close_ch in open_url.ENCLOSING_PAIRS:
				self.assertIn(open_ch, open_url.TOKEN_TERMINATORS)
				self.assertIn(close_ch, open_url.TOKEN_TERMINATORS)

		def test_terminators_are_subset_of_delimiters_setting(self):
			"""Anything find_selection breaks on must also be in the delimiters default."""
			delimiters = set(_DEFAULT_SETTINGS["delimiters"])
			self.assertEqual(open_url.TOKEN_TERMINATORS - delimiters, set())

		def test_only_documented_chars_differ(self):
			"""The delimiters setting adds exactly '\\n', '\\r', and '*' — see the comment."""
			delimiters = set(_DEFAULT_SETTINGS["delimiters"])
			self.assertEqual(delimiters - open_url.TOKEN_TERMINATORS, set("\n\r*"))

		def test_reselection_breakers_match_terminators(self):
			"""Wrapping-on-paste keys off the same set find_selection breaks on."""
			self.assertEqual(open_url._RESELECTION_BREAKERS, open_url.TOKEN_TERMINATORS)

		def test_var_brace_rule_shared_by_token_walk_and_regex(self):
			"""One ${VAR} definition drives both the token walk and the deep-link regex.

			These were once spelled separately ('[^{}]*' vs '[^{}\\s]*') and disagreed on
			'${A B}', so the token walk skipped braces the regex treated as a real pair.
			"""
			self.assertIn(open_url._VAR_BRACE_SRC, open_url._DEEP_LINK_TOKEN_RE.pattern)
			# a brace group with whitespace is a real pair, not an expansion — both agree
			self.assertEqual(open_url._var_brace_indices("${A B}/x.txt"), frozenset())
			self.assertEqual(open_url._var_brace_indices("${AB}/x.txt"), frozenset({1, 4}))

	class TestStripEnclosingPair(unittest.TestCase):
		def test_strips_each_pair(self):
			"""Every pair is stripped when it wraps the whole string."""
			for open_ch, close_ch in open_url.ENCLOSING_PAIRS:
				with self.subTest(pair=open_ch + close_ch):
					self.assertEqual(open_url.strip_enclosing_pair(open_ch + "a b" + close_ch), "a b")

		def test_leaves_unwrapped_text(self):
			"""Text with no enclosing pair is returned unchanged."""
			for text in ("~/a/b.txt", "", "a", "(unclosed", "unopened)", "[a](b)"):
				with self.subTest(text=text):
					self.assertEqual(open_url.strip_enclosing_pair(text), text)

		def test_leaves_mismatched_pair(self):
			"""A mismatched open/close combination is not stripped."""
			self.assertEqual(open_url.strip_enclosing_pair("(a b]"), "(a b]")

		def test_strips_only_one_layer(self):
			"""Nested wrapping strips a single layer per call."""
			self.assertEqual(open_url.strip_enclosing_pair('("a b")'), '"a b"')

	class TestFindEnclosingSpan(unittest.TestCase):
		"""Unit-level coverage for the enclosing-pair span matcher (pure string logic)."""

		def test_each_pair_spans_inner_text(self):
			"""Every pair returns the span inside the delimiters."""
			for open_ch, close_ch in open_url.ENCLOSING_PAIRS:
				line = open_ch + "a b c" + close_ch
				with self.subTest(pair=open_ch + close_ch):
					self.assertEqual(open_url.find_enclosing_span(line, 3), (1, 6))

		def test_none_when_not_inside_a_pair(self):
			"""Unwrapped prose yields no span."""
			self.assertIsNone(open_url.find_enclosing_span("plain text here", 5))

		def test_none_for_unmatched_opener(self):
			"""An opener with no closer isn't a pair."""
			self.assertIsNone(open_url.find_enclosing_span("(notes.txt more", 3))

		def test_none_for_pair_closed_before_cursor(self):
			"""A '[ ]' that closes before the cursor must not act as an opener."""
			self.assertIsNone(open_url.find_enclosing_span("- [ ] task here", 8))

		def test_innermost_pair_wins(self):
			"""With nested pairs the shortest span is returned."""
			line = 'x ("a b") y'
			self.assertEqual(open_url.find_enclosing_span(line, 6), (4, 7))

		def test_deep_link_suffix_keeps_wrapper(self):
			"""A ':N' after the closing delim extends the span and keeps the wrapper."""
			line = "[my file.py]:42"
			self.assertEqual(open_url.find_enclosing_span(line, 5), (0, len(line)))

		def test_var_brace_is_not_a_pair(self):
			"""${VAR} braces never form an enclosing pair."""
			self.assertIsNone(open_url.find_enclosing_span("${HOME}/Desktop", 4))

	class TestFindDeepLinkSpan(unittest.TestCase):
		"""Unit-level coverage for the deep-link token span matcher."""

		def test_finds_span_containing_cursor(self):
			"""Finds span containing cursor."""
			line = 'a.md:6:/^# x "y z"/'
			self.assertEqual(open_url.find_deep_link_span(line, 12), (0, len(line)))

		def test_returns_none_outside_token(self):
			"""Cursor in unrelated prose yields no span."""
			line = "some prose here"
			self.assertIsNone(open_url.find_deep_link_span(line, 5))

		def test_returns_none_for_web_url(self):
			"""Web URLs are never deep-link tokens."""
			self.assertIsNone(open_url.find_deep_link_span("http://example.com", 5))

		def test_returns_none_for_sharepoint_colon_url(self):
			"""SharePoint ':x:/s/' URLs must not match."""
			line = "https://amazon.sharepoint.com/:x:/s/Intuit/IQCQ?e=X0EnJ3"
			self.assertIsNone(open_url.find_deep_link_span(line, 33))

		def test_picks_the_token_under_the_cursor(self):
			"""With two links on a line, the cursor's own token wins."""
			a, b = 'x.md:1:/^a b/', 'y.md:2:/^c d/'
			line = a + " " + b
			self.assertEqual(open_url.find_deep_link_span(line, 2), (0, len(a)))
			self.assertEqual(open_url.find_deep_link_span(line, len(a) + 3), (len(a) + 1, len(line)))

		def test_no_span_for_line_number_only_link(self):
			"""Line-only links need no span matcher (the token walk handles them)."""
			self.assertIsNone(open_url.find_deep_link_span("file.py:42", 5))

	class TestSelectionMethod(unittest.TestCase):
		def test_strips_surrounding_whitespace(self):
			"""Strips surrounding whitespace."""
			view = MockView("  http://example.com  ")
			view._window = MockWindow(project_data=None)
			view.set_cursor(5)
			cmd = OpenUrlCommand(view)
			cmd.config = dict(_DEFAULT_SETTINGS)
			self.assertEqual(cmd.selection(), "http://example.com")

		def test_returns_string(self):
			"""Returns string."""
			view = MockView("file.py")
			view._window = MockWindow(project_data=None)
			cmd = OpenUrlCommand(view)
			cmd.config = dict(_DEFAULT_SETTINGS)
			self.assertIsInstance(cmd.selection(), str)

	class TestApplyPathTransform(unittest.TestCase):
		def test_simple_transform(self):
			"""Simple transform."""
			new_path, err = open_url.apply_path_transform("/tmp/x", "echo {path}")
			self.assertIsNone(err)
			self.assertEqual(new_path, "/tmp/x")

		def test_quoted_when_path_has_spaces(self):
			"""Quoted when path has spaces."""
			new_path, err = open_url.apply_path_transform("/tmp/with space", "echo {path}")
			self.assertIsNone(err)
			self.assertEqual(new_path, "/tmp/with space")

		def test_failed_transform_returns_error(self):
			"""Failed transform returns error."""
			new_path, err = open_url.apply_path_transform("/tmp/x", "false")
			self.assertIsNone(new_path)
			self.assertIn("failed", err)

	class TestCopyTransformedPathVisibility(unittest.TestCase):
		def _make_cmd(self, transform):
			"""Construct an OpenUrlCommand wired to mocks for capturing calls."""
			view = MockView()
			view._file_name = "/tmp/foo.txt"
			view._window = MockWindow(project_data=None)
			saved = _mock_sublime.load_settings
			_mock_sublime.load_settings = lambda name: _MockSettings({"copy_path_transform": transform})
			try:
				cmd = open_url.CopyTransformedPathCommand(view)
				visible = cmd.is_visible()
			finally:
				_mock_sublime.load_settings = saved
			return visible

		def test_hidden_when_unset(self):
			"""Hidden when unset."""
			self.assertFalse(self._make_cmd(""))

		def test_visible_when_set(self):
			"""Visible when set."""
			self.assertTrue(self._make_cmd("echo {path}"))

	class TestPathHopCount(unittest.TestCase):
		def test_tilde_counts_as_one_hop(self):
			"""Leading ~ is one segment."""
			self.assertEqual(open_url.path_hop_count("~/a/b/c"), 4)

		def test_dotdot_counts_as_one_hop_each(self):
			"""Each .. is one segment."""
			self.assertEqual(open_url.path_hop_count("../../x/y"), 4)

		def test_ignores_empty_and_dot_segments(self):
			"""Leading/trailing slashes and . segments don't count."""
			self.assertEqual(open_url.path_hop_count("/a//b/./c/"), 3)

		def test_backslash_separators(self):
			"""Windows-style separators split too."""
			self.assertEqual(open_url.path_hop_count("a\\b\\c"), 3)

	class TestSelectShortestPathForm(unittest.TestCase):
		def test_guam_case_prefers_tilde_over_dotdot_chain(self):
			"""The regression case: fewer hops wins even when the chain is shorter by chars."""
			rel = "../../../../../../OneDrive-amazon.com/qcst/GUAM Quick Fit Assessment.docx"
			tilde = "~/Library/CloudStorage/OneDrive-amazon.com/qcst/GUAM Quick Fit Assessment.docx"
			self.assertEqual(open_url.select_shortest_path_form(rel, tilde), tilde)

		def test_sibling_dir_prefers_relative(self):
			"""Nearby file: relative has fewer hops than tilde."""
			rel = "b/y.md"
			tilde = "~/a/b/y.md"
			self.assertEqual(open_url.select_shortest_path_form(rel, tilde), rel)

		def test_one_up_prefers_relative(self):
			"""One directory up still favors relative."""
			rel = "../z.md"
			tilde = "~/a/z.md"
			self.assertEqual(open_url.select_shortest_path_form(rel, tilde), rel)

		def test_length_breaks_hop_ties(self):
			"""Equal hop counts fall back to character length."""
			self.assertEqual(open_url.select_shortest_path_form("aaaa/bb", "a/b"), "a/b")

	class TestWrapForReselection(unittest.TestCase):
		def test_plain_path_unwrapped(self):
			"""No re-selection-breaking chars: leave the path bare."""
			self.assertEqual(open_url.wrap_for_reselection("~/a/b/c.txt"), "~/a/b/c.txt")

		def test_space_wraps_in_double_quotes(self):
			"""A space still wraps in double quotes (prior behavior)."""
			self.assertEqual(open_url.wrap_for_reselection("a/b c.txt"), '"a/b c.txt"')

		def test_apostrophe_wraps_in_double_quotes(self):
			"""The regression: apostrophe in a deep link wraps so it re-selects as one token."""
			link = "ideas.txt:4:/^catalog our team's projects/"
			self.assertEqual(open_url.wrap_for_reselection(link), '"' + link + '"')

		def test_other_terminators_wrap(self):
			"""Any find_selection terminator triggers wrapping."""
			for ch in list("`><,[]()"):
				self.assertEqual(open_url.wrap_for_reselection("a" + ch + "b"), '"a' + ch + 'b"')

		def test_avoids_quote_char_present_in_content(self):
			"""Pick a quote char not already in the content so it re-selects cleanly."""
			# contains a double quote -> fall back to single quote
			self.assertEqual(open_url.wrap_for_reselection('say "hi" now'), "'say \"hi\" now'")
			# contains both " and ' -> fall back to backtick
			self.assertEqual(open_url.wrap_for_reselection('a "b" \'c\' d'), "`a \"b\" 'c' d`")

		def test_preferred_char_wins(self):
			"""plain_text_path_wrap_char is tried before the quote fallbacks."""
			self.assertEqual(open_url.wrap_for_reselection("a/b c.txt", preferred="`"), "`a/b c.txt`")

		def test_preferred_char_present_falls_back(self):
			"""A preferred char already in the content falls through to a quote."""
			self.assertEqual(open_url.wrap_for_reselection("a `b` c", preferred="`"), '"a `b` c"')

		def test_force_wraps_clean_text(self):
			"""force wraps a deep link whose chars are all re-selection safe."""
			self.assertEqual(open_url.wrap_for_reselection("notes.txt:42", preferred="`", force=True), "`notes.txt:42`")

		def test_no_preferred_matches_prior_behavior(self):
			"""Empty preferred keeps the original quote order."""
			self.assertEqual(open_url.wrap_for_reselection("a/b c.txt", preferred=""), '"a/b c.txt"')

	class TestWrapForCopy(unittest.TestCase):
		"""copy_path_wrap_char — the copy-side mirror of plain_text_path_wrap_char."""

		def test_deep_link_always_wrapped(self):
			"""A deep link is enclosed even when every char is re-selection safe."""
			out = open_url.wrap_for_copy("notes.txt:42", {"copy_path_wrap_char": "`"}, has_loc_suffix=True)
			self.assertEqual(out, "`notes.txt:42`")

		def test_plain_path_left_bare(self):
			"""No suffix and no breaking chars: copy the path as-is."""
			out = open_url.wrap_for_copy("~/a/b/c.txt", {"copy_path_wrap_char": "`"})
			self.assertEqual(out, "~/a/b/c.txt")

		def test_plain_path_with_space_wrapped(self):
			"""A space would break re-selection, so wrap even without a suffix."""
			out = open_url.wrap_for_copy("~/a/b c.txt", {"copy_path_wrap_char": "`"})
			self.assertEqual(out, "`~/a/b c.txt`")

		def test_backtick_in_path_falls_back(self):
			"""Wrap char already present falls through to the next quote."""
			out = open_url.wrap_for_copy("a`b:42", {"copy_path_wrap_char": "`"}, has_loc_suffix=True)
			self.assertEqual(out, '"a`b:42"')

		def test_empty_setting_copies_bare(self):
			'''"" disables the copy-side wrap for links that don't need it.'''
			out = open_url.wrap_for_copy("notes.txt:42", {"copy_path_wrap_char": ""}, has_loc_suffix=True)
			self.assertEqual(out, "notes.txt:42")

		def test_empty_setting_never_wraps(self):
			'''"" is fully off — even a space-bearing path copies verbatim (prior behavior).'''
			out = open_url.wrap_for_copy("a/b c.txt:42", {"copy_path_wrap_char": ""}, has_loc_suffix=True)
			self.assertEqual(out, "a/b c.txt:42")

		def test_round_trips_through_paste_unwrap(self):
			"""A wrapped link survives paste_relative_path's strip-then-split order."""
			link = open_url.wrap_for_copy("~/notes.txt:42", {"copy_path_wrap_char": "`"}, has_loc_suffix=True)
			path, suffix = open_url.split_path_and_loc_suffix(open_url.strip_enclosing_pair(link))
			self.assertEqual((path, suffix), ("~/notes.txt", ":42"))

	# =====================================================================
	# autoactions + sentinel commands + opener fields
	# =====================================================================

	class TestSelectDefaultOpener(unittest.TestCase):
		def setUp(self):
			"""unittest setUp hook."""
			self._saved = _mock_sublime.platform
			_mock_sublime.platform = lambda: "osx"

		def tearDown(self):
			"""unittest tearDown hook."""
			_mock_sublime.platform = self._saved

		def test_no_autoactions_returns_none(self):
			"""No autoactions returns none."""
			idx, mode = open_url.select_default_opener([], [{"label": "edit"}], "x.txt")
			self.assertEqual(mode, "none")
			self.assertIsNone(idx)

		def test_endswith_matches(self):
			"""Endswith matches."""
			autoactions = [{"endswith": [".txt"], "label": "edit", "action": "auto"}]
			openers = [{"label": "edit"}, {"label": "run"}]
			idx, mode = open_url.select_default_opener(autoactions, openers, "x.txt")
			self.assertEqual((idx, mode), (0, "auto"))

		def test_pattern_matches(self):
			"""Pattern matches."""
			autoactions = [{"pattern": r"\.py$", "label": "run", "action": "menu"}]
			openers = [{"label": "edit"}, {"label": "run"}]
			idx, mode = open_url.select_default_opener(autoactions, openers, "main.py")
			self.assertEqual((idx, mode), (1, "menu"))

		def test_pattern_overrides_endswith(self):
			"""Pattern overrides endswith."""
			autoactions = [{"pattern": r"\.py$", "endswith": [".txt"], "label": "run", "action": "auto"}]
			openers = [{"label": "edit"}, {"label": "run"}]
			idx, mode = open_url.select_default_opener(autoactions, openers, "main.txt")
			self.assertEqual(mode, "none")  # pattern overrides; pattern doesn't match .txt
			idx, mode = open_url.select_default_opener(autoactions, openers, "main.py")
			self.assertEqual((idx, mode), (1, "auto"))

		def test_os_filter_excludes(self):
			"""Os filter excludes."""
			autoactions = [{"os": "windows", "endswith": [".exe"], "label": "run", "action": "auto"}]
			openers = [{"label": "run"}]
			idx, mode = open_url.select_default_opener(autoactions, openers, "x.exe")
			self.assertEqual(mode, "none")  # current platform is osx

		def test_os_filter_includes(self):
			"""Os filter includes."""
			_mock_sublime.platform = lambda: "windows"
			autoactions = [{"os": "windows", "endswith": [".exe"], "label": "run", "action": "auto"}]
			openers = [{"label": "run"}]
			idx, mode = open_url.select_default_opener(autoactions, openers, "x.exe")
			self.assertEqual((idx, mode), (0, "auto"))

		def test_invalid_action_skipped(self):
			"""Invalid action skipped."""
			autoactions = [{"endswith": [".txt"], "label": "edit", "action": "bogus"}]
			openers = [{"label": "edit"}]
			idx, mode = open_url.select_default_opener(autoactions, openers, "x.txt")
			self.assertEqual(mode, "none")

		def test_label_not_in_openers_returns_none(self):
			"""Label not in openers returns none."""
			autoactions = [{"endswith": [".txt"], "label": "ghost", "action": "auto"}]
			openers = [{"label": "edit"}]
			idx, mode = open_url.select_default_opener(autoactions, openers, "x.txt")
			self.assertEqual(mode, "none")

	class TestPrepareArgsBuiltinAndExtras(unittest.TestCase):
		"""prepare_args_and_run: sentinel dispatch + terminal/pause/pre_command."""

		def _make_cmd(self):
			"""Construct an OpenUrlCommand wired to mocks for capturing calls."""
			view = MockView()
			view._window = MockWindow(project_data=None)
			cmd = OpenUrlCommand(view)
			cmd.config = dict(_DEFAULT_SETTINGS)
			captured = {}

			def fake_run(args, kwargs):
				"""Capture (args, kwargs) instead of actually running a subprocess."""
				captured["args"] = args
				captured["kwargs"] = kwargs

			cmd.run_subprocess = fake_run

			# also stub builtin dispatchers
			calls = {}
			cmd._open_in_new_window = lambda p: calls.setdefault("new_window", p)
			cmd._system_open = lambda p: calls.setdefault("system_open", p)
			cmd._add_to_project = lambda p: calls.setdefault("add_to_project", p)
			cmd.open_file_at_location = lambda p, loc: calls.setdefault("edit", (p, loc))
			return cmd, captured, calls

		def test_sentinel_edit_in_sublime(self):
			"""Sentinel edit in sublime."""
			cmd, captured, calls = self._make_cmd()
			cmd.prepare_args_and_run({"commands": "edit_in_sublime"}, "/tmp/x")
			self.assertEqual(calls.get("edit"), ("/tmp/x", None))
			self.assertNotIn("args", captured)  # subprocess not invoked

		def test_sentinel_open_in_new_window(self):
			"""Sentinel open in new window."""
			cmd, captured, calls = self._make_cmd()
			cmd.prepare_args_and_run({"commands": "open_in_new_window"}, "/tmp/x")
			self.assertEqual(calls.get("new_window"), "/tmp/x")

		def test_open_in_new_window_uses_bundled_subl_on_macos(self):
			"""Regression: must use SharedSupport/bin/subl on macOS so the
			running ST instance handles the open with full project events
			(so listeners like AutoOpenNotes fire reliably)."""
			saved_platform = _mock_sublime.platform
			saved_exe = _mock_sublime.executable_path
			_mock_sublime.platform = lambda: "osx"
			_mock_sublime.executable_path = lambda: "/Applications/Sublime Text.app/Contents/MacOS/sublime_text"

			captured = {}

			class FakePopen:
				def __init__(self, args, **kwargs):
					"""Initialize."""
					captured["args"] = args
					captured["kwargs"] = kwargs

			saved_popen = open_url.subprocess.Popen
			open_url.subprocess.Popen = FakePopen
			try:
				view = MockView()
				view._window = MockWindow(project_data=None)
				cmd = OpenUrlCommand(view)
				cmd.config = dict(_DEFAULT_SETTINGS)
				cmd._open_in_new_window("/tmp/some_folder")
				self.assertEqual(
					captured["args"][0],
					"/Applications/Sublime Text.app/Contents/SharedSupport/bin/subl",
				)
				self.assertNotIn("-n", captured["args"])
			finally:
				_mock_sublime.platform = saved_platform
				_mock_sublime.executable_path = saved_exe
				open_url.subprocess.Popen = saved_popen

		def test_open_in_new_window_for_file_passes_parent_dir(self):
			"""When opening a file, the parent dir is passed so it becomes the
			project root and the file opens as a tab inside it."""
			saved_platform = _mock_sublime.platform
			saved_exe = _mock_sublime.executable_path
			_mock_sublime.platform = lambda: "osx"
			_mock_sublime.executable_path = lambda: "/Applications/Sublime Text.app/Contents/MacOS/sublime_text"

			captured = {}

			class FakePopen:
				def __init__(self, args, **kwargs):
					"""Initialize."""
					captured["args"] = args
					captured["kwargs"] = kwargs

			saved_popen = open_url.subprocess.Popen
			open_url.subprocess.Popen = FakePopen
			try:
				view = MockView()
				view._window = MockWindow(project_data=None)
				cmd = OpenUrlCommand(view)
				cmd.config = dict(_DEFAULT_SETTINGS)
				cmd._open_in_new_window(os.path.abspath(__file__))
				# args = [subl, parent_dir, file]
				self.assertEqual(len(captured["args"]), 3)
				self.assertEqual(captured["args"][1], os.path.dirname(os.path.abspath(__file__)))
				self.assertEqual(captured["args"][2], os.path.abspath(__file__))
				self.assertEqual(captured["kwargs"]["cwd"], os.path.dirname(os.path.abspath(__file__)))
			finally:
				_mock_sublime.platform = saved_platform
				_mock_sublime.executable_path = saved_exe
				open_url.subprocess.Popen = saved_popen

		def test_sentinel_system_open(self):
			"""Sentinel system open."""
			cmd, captured, calls = self._make_cmd()
			cmd.prepare_args_and_run({"commands": "system_open"}, "/tmp/x")
			self.assertEqual(calls.get("system_open"), "/tmp/x")

		def test_sentinel_add_to_project(self):
			"""Sentinel add to project."""
			cmd, captured, calls = self._make_cmd()
			cmd.prepare_args_and_run({"commands": "add_to_project"}, "/proj")
			self.assertEqual(calls.get("add_to_project"), "/proj")

		def test_pre_command_prefix_array(self):
			"""Pre command prefix array."""
			cmd, captured, _ = self._make_cmd()
			cmd.prepare_args_and_run({"commands": ["echo"], "pre_command": "sh"}, "/tmp/x")
			self.assertEqual(captured["args"], ["sh", "echo", "/tmp/x"])

		def test_terminal_wraps_array_macos(self):
			"""Terminal wraps array macos."""
			saved = _mock_sublime.platform
			_mock_sublime.platform = lambda: "osx"
			try:
				cmd, captured, _ = self._make_cmd()
				cmd.prepare_args_and_run({"commands": ["echo"], "terminal": True}, "/tmp/x")
				self.assertEqual(captured["args"][0], "/opt/X11/bin/xterm")
				self.assertEqual(captured["args"][1], "-e")
				self.assertIn("echo", captured["args"][2])
			finally:
				_mock_sublime.platform = saved

		def test_terminal_with_pause_appends_read_prompt(self):
			"""Terminal with pause appends read prompt."""
			saved = _mock_sublime.platform
			_mock_sublime.platform = lambda: "linux"
			try:
				cmd, captured, _ = self._make_cmd()
				cmd.prepare_args_and_run({"commands": ["echo"], "terminal": True, "pause": True}, "/tmp/x")
				self.assertIn("read -p", captured["args"][2])
			finally:
				_mock_sublime.platform = saved

		def test_terminal_windows_uses_cmd_exe(self):
			"""Terminal windows uses cmd exe."""
			saved = _mock_sublime.platform
			_mock_sublime.platform = lambda: "windows"
			try:
				cmd, captured, _ = self._make_cmd()
				cmd.prepare_args_and_run({"commands": ["echo"], "terminal": True}, "/tmp/x")
				self.assertEqual(captured["args"][0], "cmd.exe")
				self.assertEqual(captured["args"][1], "/c")
			finally:
				_mock_sublime.platform = saved

		def test_existing_opener_without_new_fields_unchanged(self):
			"""Existing opener without new fields unchanged."""
			cmd, captured, _ = self._make_cmd()
			cmd.prepare_args_and_run({"commands": ["open", "-R"]}, "/tmp/x")
			self.assertEqual(captured["args"], ["open", "-R", "/tmp/x"])
			self.assertNotIn("shell", captured["kwargs"])

	# =====================================================================
	# modify_or_search_action: panel-only fallback
	# =====================================================================

	class TestModifyOrSearchAction(unittest.TestCase):
		"""``modify_or_search_action`` always shows a quick panel: ``modify path`` first, then each web_searcher."""

		def _make_cmd(self, web_searchers):
			"""Construct an OpenUrlCommand with stubbed open_tab and quick panel."""
			view = MockView()
			view._window = MockWindow(project_data=None)
			cmd = OpenUrlCommand(view)
			cmd.config = dict(_DEFAULT_SETTINGS)
			cmd.config["web_searchers"] = web_searchers
			captured = {}
			cmd.open_tab = lambda u: captured.setdefault("opened", u)

			panel = {}

			def fake_panel(opts, on_done, *args, **kwargs):
				"""Capture quick-panel options and the on_done callback."""
				panel["opts"] = opts
				panel["on_done"] = on_done

			saved = _mock_sublime.active_window
			_mock_sublime.active_window = lambda: type("W", (), {"show_quick_panel": staticmethod(fake_panel)})
			try:
				cmd.modify_or_search_action("foo bar")
			finally:
				_mock_sublime.active_window = saved
			return cmd, captured, panel

		def test_no_searchers_shows_modify_only(self):
			"""With empty web_searchers the panel still shows the 'modify path (term)' entry as the only option."""
			cmd, captured, panel = self._make_cmd([])
			self.assertEqual(panel["opts"], ["modify path (foo bar)"])
			self.assertNotIn("opened", captured)

		def test_single_searcher_shows_panel_with_modify_last(self):
			"""One web_searcher: search entry first, modify-path entry last — both wrap the term in parens."""
			searchers = [{"label": "google search", "url": "http://google.com/search?q=", "encoding": "utf-8"}]
			cmd, captured, panel = self._make_cmd(searchers)
			self.assertEqual(panel["opts"], ["google search (foo bar)", "modify path (foo bar)"])

		def test_selecting_searcher_runs_it(self):
			"""Selecting a searcher entry (index 0) calls open_tab with the encoded query URL."""
			searchers = [{"label": "google search", "url": "http://google.com/search?q=", "encoding": "utf-8"}]
			cmd, captured, panel = self._make_cmd(searchers)
			panel["on_done"](0)
			self.assertEqual(captured.get("opened"), "http://google.com/search?q=foo%20bar")

		def test_selecting_modify_path_at_last_index(self):
			"""Selecting the last entry (modify path) opens the input panel — no open_tab call."""
			searchers = [{"label": "google search", "url": "http://google.com/search?q=", "encoding": "utf-8"}]
			cmd, captured, panel = self._make_cmd(searchers)

			input_called = {}
			cmd.view._window = type(
				"W",
				(),
				{"show_input_panel": lambda self, *a, **kw: input_called.setdefault("called", True)},
			)()
			panel["on_done"](1)
			self.assertTrue(input_called.get("called"))
			self.assertNotIn("opened", captured)

	# =====================================================================
	# Default settings file
	# =====================================================================

	def _strip_jsonc(text):
		"""Remove // line comments and trailing commas so json.loads can parse the JSONC settings."""
		out = []
		i = 0
		in_str = False
		escape = False
		while i < len(text):
			c = text[i]
			if escape:
				out.append(c)
				escape = False
				i += 1
				continue
			if in_str:
				if c == "\\":
					escape = True
					out.append(c)
				elif c == '"':
					in_str = False
					out.append(c)
				else:
					out.append(c)
				i += 1
				continue
			if c == '"':
				in_str = True
				out.append(c)
				i += 1
				continue
			# // line comment
			if c == "/" and i + 1 < len(text) and text[i + 1] == "/":
				while i < len(text) and text[i] != "\n":
					i += 1
				continue
			out.append(c)
			i += 1
		cleaned = "".join(out)
		# remove trailing commas before } or ]
		cleaned = re.sub(r",(\s*[}\]])", r"\1", cleaned)
		return cleaned

	def _load_default_settings():
		"""Load and parse the shipped open_url.sublime-settings JSONC file."""
		import json

		path = os.path.join(_here, "open_url.sublime-settings")
		with open(path) as f:
			text = f.read()
		return json.loads(_strip_jsonc(text))

	class TestDefaultSettings(unittest.TestCase):
		def setUp(self):
			"""unittest setUp hook."""
			self.defaults = _load_default_settings()

		def test_loads_without_error(self):
			"""Loads without error."""
			self.assertIsInstance(self.defaults, dict)

		def test_every_existing_key_preserved(self):
			"""Every existing key preserved."""
			for key in (
				"delimiters",
				"trailing_delimiters",
				"web_browser",
				"web_browser_path",
				"web_searchers",
				"aliases",
				"search_paths",
				"file_prefixes",
				"file_suffixes",
				"file_custom_commands",
				"folder_custom_commands",
				"other_custom_commands",
			):
				self.assertIn(key, self.defaults, f"setting {key} should still be present")

		def test_default_file_menu_labels(self):
			"""Default file menu has reveal, new window, system open — and no synthetic 'edit' or duplicate 'run'."""
			labels = [o["label"] for o in self.defaults["file_custom_commands"]]
			# 'edit' is synthesized at runtime by file_action, so it must NOT appear in defaults.
			self.assertNotIn("edit", labels)
			for expected in ("reveal", "new window", "system open"):
				self.assertIn(expected, labels)
			# 'run' was removed because it duplicated 'system open' on every platform.
			self.assertNotIn("run", labels)

		def test_default_folder_menu_labels(self):
			"""Default folder menu has new window, reveal, add to project."""
			labels = [o["label"] for o in self.defaults["folder_custom_commands"]]
			for expected in ("new window", "reveal", "add to project"):
				self.assertIn(expected, labels)

		def test_browser_search_not_in_defaults(self):
			"""``browser_search`` is no longer part of the v3 schema; ``web_searchers`` is the single source of truth."""
			self.assertNotIn("browser_search", self.defaults)

		def test_web_searchers_default_has_google(self):
			"""Default ``web_searchers`` ships with one Google entry — users can extend or empty as desired."""
			searchers = self.defaults["web_searchers"]
			self.assertEqual(len(searchers), 1)
			self.assertEqual(searchers[0]["label"], "google search")

		def test_autoactions_present(self):
			"""Autoactions present."""
			autoactions = self.defaults.get("autoactions", [])
			# txt/md auto-edit anywhere
			md_entry = next(
				(a for a in autoactions if "endswith" in a and ".md" in a["endswith"]),
				None,
			)
			self.assertIsNotNone(md_entry)
			self.assertEqual(md_entry["label"], "edit")
			self.assertEqual(md_entry["action"], "auto")
			# windows .exe auto-run
			exe_entry = next(
				(a for a in autoactions if "endswith" in a and ".exe" in a["endswith"]),
				None,
			)
			self.assertIsNotNone(exe_entry)
			self.assertEqual(exe_entry["os"], "windows")
			self.assertEqual(exe_entry["action"], "auto")

		def test_sentinel_commands_used_in_defaults(self):
			"""Sentinel commands used in defaults."""
			file_cmds = self.defaults["file_custom_commands"]
			sentinels = {o["commands"] for o in file_cmds if isinstance(o.get("commands"), str)}
			# edit_in_sublime is reachable via the synthesized "edit" entry, so it's not in
			# the explicit defaults — but system_open and open_in_new_window must be.
			self.assertIn("system_open", sentinels)
			self.assertIn("open_in_new_window", sentinels)

			folder_cmds = self.defaults["folder_custom_commands"]
			folder_sentinels = {o["commands"] for o in folder_cmds if isinstance(o.get("commands"), str)}
			self.assertIn("open_in_new_window", folder_sentinels)
			self.assertIn("add_to_project", folder_sentinels)

		def test_file_suffixes_default_preserved(self):
			"""File suffixes default preserved."""
			self.assertIn(".js", self.defaults["file_suffixes"])

	class TestDefaultAutoactionsBehavior(unittest.TestCase):
		"""End-to-end: shipped defaults make .txt/.md auto-edit, etc."""

		def setUp(self):
			"""unittest setUp hook."""
			self.defaults = _load_default_settings()

		def test_md_auto_edits_on_macos(self):
			"""Md auto edits on macos."""
			saved = _mock_sublime.platform
			_mock_sublime.platform = lambda: "osx"
			try:
				openers = match_openers(self.defaults["file_custom_commands"], "/tmp/x.md")
				synthetic = [{"label": "edit"}, *openers]
				idx, mode = open_url.select_default_opener(self.defaults["autoactions"], synthetic, "/tmp/x.md")
				self.assertEqual(mode, "auto")
				self.assertEqual(synthetic[idx]["label"], "edit")
			finally:
				_mock_sublime.platform = saved

		def test_exe_auto_runs_on_windows(self):
			"""Exe files auto-pick the 'system open' action on Windows."""
			saved = _mock_sublime.platform
			_mock_sublime.platform = lambda: "windows"
			try:
				openers = match_openers(self.defaults["file_custom_commands"], "/tmp/x.exe")
				synthetic = [{"label": "edit"}, *openers]
				idx, mode = open_url.select_default_opener(self.defaults["autoactions"], synthetic, "/tmp/x.exe")
				self.assertEqual(mode, "auto")
				self.assertEqual(synthetic[idx]["label"], "system open")
			finally:
				_mock_sublime.platform = saved

		def test_random_extension_falls_through(self):
			"""Random extension falls through."""
			saved = _mock_sublime.platform
			_mock_sublime.platform = lambda: "osx"
			try:
				openers = match_openers(self.defaults["file_custom_commands"], "/tmp/x.zzznottld")
				synthetic = [{"label": "edit"}, *openers]
				idx, mode = open_url.select_default_opener(
					self.defaults["autoactions"], synthetic, "/tmp/x.zzznottld"
				)
				self.assertEqual(mode, "none")
			finally:
				_mock_sublime.platform = saved

	class TestPanelPlaceholder(unittest.TestCase):
		"""Every quick panel names what the cascade *resolved*, not the text that was selected."""

		def test_shorten_home_collapses_the_home_prefix(self):
			"""Home becomes ~; a path merely starting with the same chars is left alone."""
			home = os.path.expanduser("~")
			self.assertEqual(open_url.shorten_home(home + "/a/b.txt"), "~/a/b.txt")
			self.assertEqual(open_url.shorten_home(home), "~")
			self.assertEqual(open_url.shorten_home(home + "x/a.txt"), home + "x/a.txt")
			self.assertEqual(open_url.shorten_home("/tmp/a.txt"), "/tmp/a.txt")

		def test_format_location_round_trips_every_deep_link_form(self):
			"""The suffix shown is the suffix that produced the location."""
			cases = [
				(None, ""),
				({"type": "line", "value": 42}, ":42"),
				({"type": "range", "start": 1, "end": 9}, ":1-9"),
				({"type": "search", "value": "txt", "line": None}, ':"txt"'),
				({"type": "search", "value": "txt", "line": 7}, ':7:"txt"'),
				({"type": "regex", "value": "^a", "line": None}, ":/^a/"),
				({"type": "regex", "value": "^a", "line": 7}, ":7:/^a/"),
			]
			for location, want in cases:
				with self.subTest(location=location):
					self.assertEqual(open_url.format_location(location), want)

		def test_placeholder_shows_resolved_path_with_glyph(self):
			"""A file placeholder carries the resolved path, not the selected word."""
			self.assertEqual(open_url.panel_placeholder("file", "/tmp/src/users.js"), "\U0001f4c4 /tmp/src/users.js")
			self.assertEqual(open_url.panel_placeholder("folder", "/tmp/src"), "\U0001f4c1 /tmp/src")
			self.assertEqual(
				open_url.panel_placeholder("file", "/tmp/a.txt", {"type": "line", "value": 42}),
				"\U0001f4c4 /tmp/a.txt:42",
			)

		def test_placeholder_leaves_non_paths_unshortened(self):
			"""'other' and 'search' targets aren't filesystem paths, so no ~ collapsing."""
			self.assertEqual(open_url.panel_placeholder("other", "some text"), "◆ some text")
			self.assertEqual(open_url.panel_placeholder("search", "foo bar"), "\U0001f50d foo bar")

		def test_glyphs_render_outside_the_control_pictures_block(self):
			"""Regression on PR #67's U+241C, which shows as an empty box in most coding fonts."""
			for kind, glyph in open_url.PANEL_GLYPHS.items():
				with self.subTest(kind=kind):
					self.assertFalse(0x2400 <= ord(glyph) <= 0x243F, "%s uses a control picture" % kind)

		def _panel_for(self, path, autoactions=None, openers=None):
			"""Run file_action with a fake quick panel; return the captured args/kwargs."""
			view = MockView()
			view._window = MockWindow(project_data=None)
			cmd = OpenUrlCommand(view)
			cmd.config = dict(_DEFAULT_SETTINGS)
			cmd.config["autoactions"] = autoactions or []
			cmd.config["file_custom_commands"] = openers or []
			panel = {}

			def fake_panel(opts, on_done, *args, **kwargs):
				"""Capture everything the panel was called with."""
				panel["opts"] = opts
				panel["args"] = args
				panel["kwargs"] = kwargs

			saved = _mock_sublime.active_window
			_mock_sublime.active_window = lambda: type("W", (), {"show_quick_panel": staticmethod(fake_panel)})
			try:
				cmd.file_action(path, True, "users")
			finally:
				_mock_sublime.active_window = saved
			return panel

		def test_file_panel_placeholder_is_the_resolved_path(self):
			"""The selected text was 'users'; the panel must name what it resolved to."""
			panel = self._panel_for("/tmp/src/users.js")
			self.assertEqual(panel["kwargs"]["placeholder"], "\U0001f4c4 /tmp/src/users.js")
			self.assertNotIn("users\u0000", panel["kwargs"]["placeholder"])  # not the raw selection alone
			self.assertNotEqual(panel["kwargs"]["placeholder"], "\U0001f4c4 users")

		def test_autoaction_menu_prehighlight_survives_the_placeholder(self):
			"""Regression on PR #67: adding a placeholder must not drop the autoactions selected_index."""
			autoactions = [{"endswith": [".pdf"], "label": "reveal", "action": "menu"}]
			openers = [{"label": "reveal", "commands": ["open", "-R"]}]
			panel = self._panel_for("/tmp/a.pdf", autoactions=autoactions, openers=openers)
			# args are (flags, selected_index, on_highlight); 'reveal' is index 1 after the synthetic 'edit'
			self.assertEqual(panel["args"][1], 1)
			self.assertEqual(panel["kwargs"]["placeholder"], "\U0001f4c4 /tmp/a.pdf")

		def test_no_autoaction_leaves_nothing_prehighlighted(self):
			"""Without a matching autoaction the panel opens with no row selected."""
			panel = self._panel_for("/tmp/x.zzznottld")
			self.assertEqual(panel["args"][1], -1)

	class TestUserOverrideReplacesDefaults(unittest.TestCase):
		"""Regression: user setting in load_settings cleanly replaces a default list."""

		def test_project_replaces_defaults(self):
			# merge_settings reads from sublime.load_settings (user-merged) and then layers project on top.
			"""Project replaces defaults."""
			data = {"file_custom_commands": [{"label": "ONLY", "commands": ["echo"]}]}
			saved = _mock_sublime.load_settings
			_mock_sublime.load_settings = lambda name: _MockSettings(data)
			try:
				result = merge_settings(MockWindow(project_data=None), ["file_custom_commands"])
				self.assertEqual(len(result["file_custom_commands"]), 1)
				self.assertEqual(result["file_custom_commands"][0]["label"], "ONLY")
			finally:
				_mock_sublime.load_settings = saved

	class TestReadAnchorConfig(unittest.TestCase):
		"""read_anchor_config(): unknown units and junk lengths fall back rather than raise."""

		def test_defaults_when_unset(self):
			"""Nothing configured means 5 words."""
			self.assertEqual(open_url.read_anchor_config(_MockSettings({})), ("words", 5, None))

		def test_explicit_values_pass_through(self):
			"""Valid unit + length are used as given."""
			cfg = _MockSettings({"deep_link_anchor_unit": "chars", "deep_link_anchor_length": 20})
			self.assertEqual(open_url.read_anchor_config(cfg), ("chars", 20, None))

		def test_unknown_unit_falls_back_to_words(self):
			"""A typo'd unit shouldn't silently disable anchors."""
			cfg = _MockSettings({"deep_link_anchor_unit": "letters", "deep_link_anchor_length": 3})
			self.assertEqual(open_url.read_anchor_config(cfg), ("words", 3, None))

		def test_per_unit_default_length(self):
			"""chars with no length gets 40, not the 5 that suits words."""
			self.assertEqual(open_url.read_anchor_config(_MockSettings({"deep_link_anchor_unit": "chars"})), ("chars", 40, None))

		def test_invalid_length_falls_back(self):
			"""Zero, negative, bool, float, and string lengths all fall back to the unit default."""
			for bad in (0, -1, True, 2.5, "20", None):
				with self.subTest(bad=bad):
					cfg = _MockSettings({"deep_link_anchor_unit": "chars", "deep_link_anchor_length": bad})
					self.assertEqual(open_url.read_anchor_config(cfg), ("chars", 40, None))

		def test_min_length_passes_through_for_chars(self):
			"""A valid min below the length is returned for chars."""
			cfg = {"deep_link_anchor_unit": "chars", "deep_link_anchor_length": 13, "deep_link_anchor_min_length": 7}
			self.assertEqual(open_url.read_anchor_config(cfg), ("chars", 13, 7))

		def test_invalid_min_length_disables_snapping(self):
			"""Junk, zero, >= length, or words mode all mean no min."""
			for unit, bad in (("chars", 0), ("chars", -1), ("chars", True), ("chars", "7"), ("chars", 13), ("chars", 20), ("words", 2)):
				with self.subTest(unit=unit, bad=bad):
					cfg = {"deep_link_anchor_unit": unit, "deep_link_anchor_length": 13, "deep_link_anchor_min_length": bad}
					self.assertIsNone(open_url.read_anchor_config(cfg)[2])

		def test_accepts_plain_dict(self):
			"""Works against a merged project-settings dict, not just a Settings object."""
			self.assertEqual(open_url.read_anchor_config({"deep_link_anchor_length": 2}), ("words", 2, None))

	class TestBuildAnchorRegex(unittest.TestCase):
		"""build_anchor_regex(): truncation by unit, escaping, and gap handling."""

		def test_words_default(self):
			"""Five words, single spaces kept literal."""
			self.assertEqual(open_url.build_anchor_regex("a b c d e f g"), "a b c d e")

		def test_words_stops_at_length(self):
			"""Word mode never cuts mid-word."""
			self.assertEqual(open_url.build_anchor_regex("alpha beta gamma", "words", 2), "alpha beta")

		def test_chars_cuts_mid_word(self):
			"""Char mode is a blunt character count."""
			self.assertEqual(open_url.build_anchor_regex("alpha beta gamma", "chars", 8), "alpha be")

		def test_chars_min_snaps_to_word_boundary(self):
			"""With a min, a mid-word cut backs off to the previous word end."""
			line = "# 2026-10-06 Tues Onboarding"
			self.assertEqual(open_url.build_anchor_regex(line, "chars", 20, 10), "# 2026-10-06 Tues")
			self.assertEqual(open_url.build_anchor_regex(line, "chars", 13, 7), "# 2026-10-06")

		def test_chars_min_falls_back_to_hard_cut(self):
			"""Snapping that would leave fewer than min chars hard-cuts instead."""
			self.assertEqual(open_url.build_anchor_regex("ab extraordinarily", "chars", 13, 7), "ab extraordin")
			self.assertEqual(open_url.build_anchor_regex("https://example.com/long", "chars", 13, 7), r"https:\/\/examp")

		def test_chars_min_keeps_cut_already_on_boundary(self):
			"""A cut that lands on or just after a gap keeps its last word."""
			self.assertEqual(open_url.build_anchor_regex("alpha beta gamma", "chars", 10, 3), "alpha beta")
			self.assertEqual(open_url.build_anchor_regex("alpha beta gamma", "chars", 11, 3), "alpha beta")
			self.assertEqual(open_url.build_anchor_regex("alpha beta", "chars", 13, 7), "alpha beta")

		def test_chars_min_tab_gap(self):
			"""Snapping across a tab still emits \\s+ for the gap."""
			self.assertEqual(open_url.build_anchor_regex("alpha\tbeta gamma", "chars", 13, 3), r"alpha\s+beta")

		def test_regex_metachars_escaped(self):
			"""Metacharacters in the line body are escaped, including the / delimiter."""
			self.assertEqual(open_url.build_anchor_regex("a.b*c(d)/e", "chars", 20), r"a\.b\*c\(d\)\/e")

		def test_non_single_space_gaps_become_backslash_s(self):
			"""Tabs and runs of spaces can't be emitted literally and still match."""
			self.assertEqual(open_url.build_anchor_regex("a\tb  c", "words", 3), r"a\s+b\s+c")

		def test_trailing_gap_trimmed(self):
			"""Neither unit may leave a trailing space or \\s+ on the result."""
			self.assertEqual(open_url.build_anchor_regex("ab cd", "chars", 3), "ab")
			self.assertEqual(open_url.build_anchor_regex("ab\tcd", "chars", 3), "ab")

		def test_single_word_line(self):
			"""A one-word line has no gaps to reason about."""
			self.assertEqual(open_url.build_anchor_regex("single", "words", 5), "single")

		def test_result_always_matches_source(self):
			"""The whole point: the emitted regex matches the line it came from."""
			for text in ("a.b*c  d", "team's   plan | next?", "one\ttwo three", "x"):
				for unit in ("words", "chars"):
					for length in (1, 3, 5, 50):
						with self.subTest(text=text, unit=unit, length=length):
							self.assertRegex(text, open_url.build_anchor_regex(text, unit, length))
					for length, min_length in ((5, 2), (8, 3), (13, 7)):
						with self.subTest(text=text, length=length, min_length=min_length):
							self.assertRegex(text, open_url.build_anchor_regex(text, "chars", length, min_length))

	class TestCopyDeepLinkBuildsLink(unittest.TestCase):
		"""Smoke test the link-building branches without exercising the subprocess path."""

		def _run(self, text, cursor=None, selection=None, line_only=False, wrap="", anchor=None):
			"""Helper that drives CopyDeepLinkCommand under controlled conditions.

			``wrap`` defaults to "" so these cases assert the link construction itself;
			the copy_path_wrap_char enclosure is covered separately below.
			``anchor`` is an optional (unit, length[, min_length]) tuple; omitted means the defaults.
			"""
			view = MockView(text)
			view._file_name = "/tmp/foo.md"
			view._window = MockWindow(project_data=None)
			if selection is not None:
				view.set_selection(*selection)
			elif cursor is not None:
				view.set_cursor(cursor)
			captured = {}
			saved_clip = _mock_sublime.set_clipboard
			saved_settings = _mock_sublime.load_settings
			_mock_sublime.set_clipboard = lambda x: captured.setdefault("clip", x)
			cfg = {"copy_path_transform": "", "deep_link_line_number_only": line_only, "copy_path_wrap_char": wrap}
			if anchor is not None:
				cfg["deep_link_anchor_unit"], cfg["deep_link_anchor_length"] = anchor[:2]
				if len(anchor) > 2: cfg["deep_link_anchor_min_length"] = anchor[2]
			_mock_sublime.load_settings = lambda name: _MockSettings(cfg)
			try:
				cmd = open_url.CopyDeepLinkCommand(view)
				cmd.run()
			finally:
				_mock_sublime.set_clipboard = saved_clip
				_mock_sublime.load_settings = saved_settings
			return captured.get("clip")

		def test_empty_blank_line_uses_line_number(self):
			"""Empty blank line uses line number."""
			link = self._run("hello\n\nworld", cursor=6)  # cursor on the blank line
			self.assertEqual(link, "/tmp/foo.md:2")

		def test_empty_non_blank_line_uses_regex(self):
			"""Empty non blank line uses regex."""
			link = self._run("hello world\nfoo bar", cursor=0)
			# combined form: file:LINE:/regex/
			self.assertTrue(link.startswith("/tmp/foo.md:1:/^"))

		def test_regex_joins_words_with_literal_space(self):
			"""Single spaces stay literal so the link reads cleanly."""
			link = self._run('# 2026 "The Brothers"\nnext', cursor=0)
			self.assertEqual(link, '/tmp/foo.md:1:/^# 2026 "The Brothers"/')

		def test_regex_uses_backslash_s_for_non_single_space_gaps(self):
			"""Tabs and multi-space runs become \\s+ (a literal space wouldn't match)."""
			link = self._run("a\tb  c\nnext", cursor=0)
			self.assertEqual(link, "/tmp/foo.md:1:/^a\\s+b\\s+c/")

		def test_regex_indent_prefix_tolerates_reindent(self):
			"""Leading indentation becomes ^\\s* rather than literal whitespace."""
			link = self._run("\t\tfoo bar\nnext", cursor=2)
			self.assertEqual(link, "/tmp/foo.md:1:/^\\s*foo bar/")

		def test_generated_regex_matches_its_own_line(self):
			"""Whatever we emit must match the line it was copied from."""
			for text in (
				'# 2026-08-05 "The Containment Brothers"',
				"hello world foo bar baz qux",
				"\t\tindented line here with words",
				"a.b*c  d",
				"team's   plan | next?",
				"| `col` | `false` | When true",
				"one\ttwo three four five",
				"single",
			):
				with self.subTest(text=text):
					link = self._run(text + "\nnext", cursor=len(text))
					_, loc = parse_file_location(link)
					self.assertIsNotNone(loc, "link did not parse: %s" % link)
					if loc["type"] != "regex":
						continue
					self.assertRegex(text, loc["value"])

		def test_anchor_unit_chars_truncates_mid_word(self):
			"""deep_link_anchor_unit=chars takes a raw character count, word boundaries be damned."""
			link = self._run("hello world foo bar\nnext", cursor=0, anchor=("chars", 14))
			self.assertEqual(link, "/tmp/foo.md:1:/^hello world fo/")

		def test_anchor_unit_chars_trims_trailing_gap(self):
			"""A cut landing inside a gap must not leave a dangling space/\\s+ in the regex."""
			self.assertEqual(self._run("ab cd\nnext", cursor=0, anchor=("chars", 3)), "/tmp/foo.md:1:/^ab/")
			self.assertEqual(self._run("ab\t\tcd\nnext", cursor=0, anchor=("chars", 4)), "/tmp/foo.md:1:/^ab/")

		def test_anchor_chars_min_snaps_to_word(self):
			"""deep_link_anchor_min_length makes chars stop at a word boundary end to end."""
			link = self._run("# 2026-10-06 Tues Onboarding\nnext", cursor=0, anchor=("chars", 13, 7))
			self.assertEqual(link, "/tmp/foo.md:1:/^# 2026-10-06/")

		def test_anchor_unit_words_honors_length(self):
			"""deep_link_anchor_length changes how many words the anchor covers."""
			self.assertEqual(self._run("a b c d e f\nnext", cursor=0, anchor=("words", 2)), "/tmp/foo.md:1:/^a b/")
			self.assertEqual(self._run("a b c d e f\nnext", cursor=0, anchor=("words", 6)), "/tmp/foo.md:1:/^a b c d e f/")

		def test_anchor_length_longer_than_line_uses_whole_line(self):
			"""Asking for more than the line holds is not an error -- take what's there."""
			for anchor in (("words", 99), ("chars", 99)):
				with self.subTest(anchor=anchor):
					self.assertEqual(self._run("a b\nnext", cursor=0, anchor=anchor), "/tmp/foo.md:1:/^a b/")

		def test_generated_regex_matches_its_own_line_under_any_anchor(self):
			"""The self-match invariant must hold for every anchor setting, not just the default."""
			for text in (
				'# 2026-08-05 "The Containment Brothers"',
				"hello world foo bar baz qux",
				"\t\tindented line here with words",
				"a.b*c  d",
				"team's   plan | next?",
				"| `col` | `false` | When true",
				"one\ttwo three four five",
				"single",
				"a\\b (c) [d]",
			):
				for unit in ("words", "chars"):
					for length in (1, 2, 3, 5, 8, 20, 40):
						with self.subTest(text=text, unit=unit, length=length):
							link = self._run(text + "\nnext", cursor=len(text), anchor=(unit, length))
							_, loc = parse_file_location(link)
							self.assertIsNotNone(loc, "link did not parse: %s" % link)
							if loc["type"] != "regex":
								continue
							self.assertRegex(text, loc["value"])

		def test_text_selected_uses_search(self):
			"""Text selected uses search."""
			link = self._run("hello world\nfoo bar", selection=(0, 5))
			self.assertEqual(link, '/tmp/foo.md:1:"hello"')

		def test_line_only_collapses_to_line_number(self):
			# deep_link_line_number_only=True drops the regex/search part entirely
			"""Line only collapses to line number."""
			link = self._run("hello world\nfoo bar", selection=(0, 5), line_only=True)
			self.assertEqual(link, "/tmp/foo.md:1")

		def test_line_only_blank_line_still_emits_line_number(self):
			"""Line only blank line still emits line number."""
			link = self._run("a\n\nb", cursor=2, line_only=True)
			self.assertEqual(link, "/tmp/foo.md:2")

		def test_copied_link_round_trips_through_parse_and_reselect(self):
			"""A copied link must parse back AND re-select from any cursor position.

			Covers the end-to-end path a real user hits: copy the link, paste it
			somewhere, put the cursor in it, run Open URL.
			"""
			for text in (
				'# 2026-08-05 "The Containment Brothers"',
				"def parse_file_location(text):",
				"key: value here",
				"if x:",
				"a.b*c  d",
				"team's   plan | next?",
				"hello world foo bar baz qux",
				"\t\tindented line here with words",
			):
				with self.subTest(text=text):
					link = self._run(text + "\nnext", cursor=len(text))
					path, loc = parse_file_location(link)
					self.assertIsNotNone(loc, "did not parse: %s" % link)
					self.assertEqual(path, "/tmp/foo.md")
					if loc["type"] == "regex":
						self.assertRegex(text, loc["value"])
					# re-selection: cursor anywhere in the pasted link grabs all of it
					for col in (0, len(link) // 2, len(link) - 1):
						self.assertEqual(_expand(link, col), link, "col %d of %s" % (col, link))

		def test_wrap_char_encloses_copied_link(self):
			"""copy_path_wrap_char encloses the whole link, suffix included."""
			link = self._run("hello\n\nworld", cursor=6, wrap="`")
			self.assertEqual(link, "`/tmp/foo.md:2`")

		def test_wrap_char_encloses_regex_form(self):
			"""The regex form -- quotes, spaces and all -- comes out enclosed once."""
			link = self._run('# 2026 "The Brothers"\nnext', cursor=0, wrap="`")
			self.assertEqual(link, '`/tmp/foo.md:1:/^# 2026 "The Brothers"/`')

		def test_wrap_char_present_in_link_falls_back(self):
			"""A backtick in the line content forces the next available quote."""
			link = self._run("a `b` c\nnext", cursor=0, wrap="`")
			self.assertTrue(link.startswith('"') and link.endswith('"'), link)

		def test_wrapped_link_still_parses_after_unwrap(self):
			"""Stripping the pair (what paste does) leaves a parseable deep link."""
			link = self._run("hello world foo bar baz\nnext", cursor=0, wrap="`")
			path, loc = parse_file_location(open_url.strip_enclosing_pair(link))
			self.assertEqual(path, "/tmp/foo.md")
			self.assertEqual(loc["type"], "regex")

		def test_legacy_line_only_form_parses(self):
			# Just :42 — the original form, no regex / no search
			"""Legacy line only form parses."""
			path, loc = parse_file_location("/tmp/foo.md:42")
			self.assertEqual(path, "/tmp/foo.md")
			self.assertEqual(loc, {"type": "line", "value": 42})

		def test_legacy_regex_only_form_parses(self):
			# Just :/regex/ — older deep links from before this feature
			"""Legacy regex only form parses."""
			path, loc = parse_file_location("/tmp/foo.md:/^http/")
			self.assertEqual(path, "/tmp/foo.md")
			self.assertEqual(loc, {"type": "regex", "value": "^http", "line": None})

		def test_legacy_search_only_form_parses(self):
			"""Legacy search only form parses."""
			path, loc = parse_file_location('/tmp/foo.md:"hello"')
			self.assertEqual(path, "/tmp/foo.md")
			self.assertEqual(loc, {"type": "search", "value": "hello", "line": None})

		def test_combined_form_parses(self):
			# New form emitted by current Copy Deep Link
			"""Combined form parses."""
			path, loc = parse_file_location("/tmp/foo.md:11:/^\\s*http/")
			self.assertEqual(path, "/tmp/foo.md")
			self.assertEqual(loc, {"type": "regex", "value": r"^\s*http", "line": 11})

	class TestNavigateInView(unittest.TestCase):
		"""Verify _navigate_in_view picks the right match for each location form."""

		def _make_view_and_cmd(self, text):
			"""Construct a (MockView, OpenUrlCommand) pair for navigation tests."""
			view = MockView(text)
			view._window = MockWindow(project_data=None)
			cmd = OpenUrlCommand(view)
			cmd.config = dict(_DEFAULT_SETTINGS)
			# MockView.size and substr are enough for view.find via a stub
			return view, cmd

		def _stub_find(self, view, matches_by_offset):
			"""Stub view.find to return the first match >= offset, or empty."""

			class _Empty:
				def empty(self):
					"""True when the region has zero length."""
					return True

				def begin(self):
					"""Return the lower endpoint of the region."""
					return 0

				def end(self):
					"""Return the upper endpoint of the region."""
					return 0

			def find(pattern, start, flags):
				# find first match in matches_by_offset whose begin >= start
				"""find."""
				for region in matches_by_offset:
					if region.begin() >= start:
						return region
				return _Empty()

			view.find = find
			view.show_at_center = lambda r: None
			view.text_point = lambda row, col: 0  # only used when no matches
			view.sel = lambda: type("S", (), {"clear": lambda self: None, "add": lambda self, r: None})()

		def test_regex_only_picks_first_match(self):
			"""Regex only picks first match."""
			view, cmd = self._make_view_and_cmd("a" * 100)
			self._stub_find(view, [_MockRegion(5, 10), _MockRegion(50, 55)])
			chosen = []
			view.show_at_center = lambda r: chosen.append(r)
			cmd._navigate_in_view(view, {"type": "regex", "value": "x", "line": None})
			self.assertEqual(chosen[0].begin(), 5)

		def test_combined_picks_match_nearest_line_hint(self):
			# Build a 20-line file ("aaa\naaa\n...").  Each line is 4 chars including newline.
			"""Combined picks match nearest line hint."""
			text = "\n".join(["aaa"] * 20)
			view, cmd = self._make_view_and_cmd(text)
			# row 1 begins at offset 4; row 10 begins at offset 40.
			row1 = _MockRegion(4, 7)
			row10 = _MockRegion(40, 43)
			self._stub_find(view, [row1, row10])
			chosen = []
			view.show_at_center = lambda r: chosen.append(r)
			# line hint = 11 (1-based) → row 10 (0-based) wins over row 1
			cmd._navigate_in_view(view, {"type": "regex", "value": "aaa", "line": 11})
			self.assertEqual(view.rowcol(chosen[0].begin())[0], 10)

		def test_range_selects_all_lines_inclusive(self):
			"""Range selects all lines inclusive."""
			text = "\n".join("line%d" % (i + 1) for i in range(20))
			view, cmd = self._make_view_and_cmd(text)
			chosen = []
			view.show_at_center = lambda r: chosen.append(r)
			captured = []

			class _Sel:
				def clear(self):
					"""Clear the selections."""
					pass

				def add(self, r):
					"""Capture a region added to the selection."""
					captured.append(r)

			view.sel = lambda: _Sel()
			# MockView already implements text_point via line() — but it doesn't.
			# text_point(row, col) maps to byte offset of (row, col).
			def text_point(row, col):
				"""Map (row, col) to a byte offset in the mock view's text."""
				offset = 0
				for i in range(row):
					nl = text.find("\n", offset)
					if nl == -1:
						return offset
					offset = nl + 1
				return offset + col

			view.text_point = text_point
			cmd._navigate_in_view(view, {"type": "range", "start": 3, "end": 5})
			# rows are 0-indexed: start row 2 ("line3"), end row 4 ("line5")
			self.assertEqual(len(captured), 1)
			region = captured[0]
			self.assertEqual(view.substr(region), "line3\nline4\nline5")

		def test_combined_falls_back_to_line_when_no_match(self):
			"""Combined falls back to line when no match."""
			text = "\n".join(["aaa"] * 20)
			view, cmd = self._make_view_and_cmd(text)
			self._stub_find(view, [])  # no matches
			chosen = []
			view.show_at_center = lambda r: chosen.append(r)
			view.text_point = lambda row, col: row  # not realistic but we just need a region added
			cmd._navigate_in_view(view, {"type": "regex", "value": "zzz", "line": 7})
			# Fallback path adds a region; chosen is non-empty
			self.assertTrue(len(chosen) >= 1)

	class TestWindowFlags(unittest.TestCase):
		"""no_window() hides a child console on Windows."""

		def _with_platform(self, platform, fn):
			"""Call fn() with sublime.platform() stubbed to platform.

			Faking windows off windows also needs subprocess.CREATE_NO_WINDOW, which CPython only
			defines on windows -- the reason no_window() keeps that reference inside its platform
			branch. Added here for the duration of the call, then removed.
			"""
			saved = _mock_sublime.platform
			_mock_sublime.platform = lambda: platform
			added_flag = platform == "windows" and not hasattr(open_url.subprocess, "CREATE_NO_WINDOW")
			if added_flag: open_url.subprocess.CREATE_NO_WINDOW = 0x08000000
			try:
				return fn()
			finally:
				_mock_sublime.platform = saved
				if added_flag: del open_url.subprocess.CREATE_NO_WINDOW

		def test_no_window_sets_create_no_window_on_windows(self):
			"""No window sets create no window on windows."""
			kwargs = self._with_platform("windows", open_url.no_window)
			self.assertEqual(kwargs["creationflags"] & 0x08000000, 0x08000000)

		def test_no_window_preserves_existing_kwargs_and_flags(self):
			"""No window preserves existing kwargs and flags."""
			kwargs = self._with_platform("windows", lambda: open_url.no_window({"cwd": "/tmp", "creationflags": 0x1}))
			self.assertEqual(kwargs["cwd"], "/tmp")
			self.assertEqual(kwargs["creationflags"], 0x1 | 0x08000000)

		def test_no_window_is_a_noop_off_windows(self):
			"""No window is a noop off windows."""
			for platform in ("osx", "linux"):
				self.assertNotIn("creationflags", self._with_platform(platform, open_url.no_window))

	class TestHeadingAnchors(unittest.TestCase):
		"""heading_slug() / find_heading_slug_row(): markdown '#slug' resolves to a heading row."""

		def test_slug_matches_github_rules(self):
			"""Lowercase, punctuation dropped, spaces to hyphens, underscores kept."""
			self.assertEqual(open_url.heading_slug("Quick Product Guidance Needs"), "quick-product-guidance-needs")
			self.assertEqual(open_url.heading_slug("Q&A: What's Next?"), "qa-whats-next")
			self.assertEqual(open_url.heading_slug("A — B"), "a-b")
			self.assertEqual(open_url.heading_slug("snake_case Name"), "snake_case-name")
			self.assertEqual(open_url.heading_slug("`code` and **bold**"), "code-and-bold")
			self.assertEqual(open_url.heading_slug("See [the docs](~/a.md)"), "see-the-docs")

		def test_setext_headings_are_not_matched(self):
			"""Only ATX ('#') headings are indexed."""
			doc = "Overview\n--------\n"
			self.assertIsNone(open_url.find_heading_slug_row(doc, "#overview"))

		def test_closing_hashes_trimmed(self):
			"""A '## Title ##' heading slugs off the title alone."""
			self.assertEqual(open_url.find_heading_slug_row("## Title ##\n", "#title"), 0)

		def test_yaml_cases(self):
			"""Yaml cases."""
			doc = _CASES.get("heading_anchor_doc", "")
			for c in _CASES.get("heading_anchor_cases", []):
				with self.subTest(c["label"]):
					self.assertEqual(open_url.find_heading_slug_row(doc, c["anchor"]), c["expected"])

		class _Sel(list):
			"""The bits of sublime's selection collection goto_heading_anchor touches."""

			def add(self, region):
				"""Append ``region`` to the selection."""
				self.append(region)

		def _cmd(self, text, cursor=0):
			"""An OpenUrlCommand over ``text``, with search dispatch captured instead of run."""
			view = MockView(text)
			view._window = MockWindow(project_data=None)
			view.set_cursor(cursor)
			view._selections = self._Sel(view._selections)
			view.centered = None
			lines = text.split("\n")
			view.text_point = lambda row, col: sum(len(l) + 1 for l in lines[:row]) + col
			view.show_at_center = lambda point: setattr(view, "centered", point)
			cmd = OpenUrlCommand(view)
			cmd.config = dict(_DEFAULT_SETTINGS)
			cmd.searched = []
			cmd.modify_or_search_action = cmd.searched.append
			return cmd, view

		def test_handle_jumps_to_the_heading(self):
			"""handle('#slug') moves the cursor to the heading row instead of searching."""
			doc = _CASES.get("heading_anchor_doc", "")
			cmd, view = self._cmd(doc)
			cmd.handle("#quick-product-guidance-needs", show_menu=False)
			expected = view.text_point(doc.split("\n").index("## Quick Product Guidance Needs"), 0)
			self.assertEqual([r.begin() for r in view.sel()], [expected])
			self.assertEqual(view.centered, expected)
			self.assertEqual(cmd.searched, [])

		def test_run_from_a_toc_bullets_lead_in(self):
			"""Cursor in the indent or on the marker of a TOC bullet opens its anchor."""
			doc = _CASES.get("heading_anchor_doc", "")
			lines = doc.split("\n")
			toc_row = lines.index("4. [Quick Product Guidance Needs](#quick-product-guidance-needs)")
			heading_row = lines.index("## Quick Product Guidance Needs")
			line_begin = sum(len(l) + 1 for l in lines[:toc_row])
			for col in (0, 2, 3):  # start of line, after "4.", after "4. "
				cmd, view = self._cmd(doc, cursor=line_begin + col)
				cmd.run()
				expected = view.text_point(heading_row, 0)
				self.assertEqual([r.begin() for r in view.sel()], [expected], "col %d" % col)
				self.assertEqual(cmd.searched, [], "col %d" % col)

		def test_handle_falls_through_for_an_unmatched_hashtag(self):
			"""A '#hashtag' with no matching heading still reaches the search action."""
			cmd, view = self._cmd(_CASES.get("heading_anchor_doc", ""))
			cmd.handle("#hashtag", show_menu=False)
			self.assertIsNone(view.centered)
			self.assertEqual(cmd.searched, ["#hashtag"])


	class TestSameFileDotLink(unittest.TestCase):
		"""``.:42:/^foo/`` — a deep link back into the file being edited, path dropped."""

		def setUp(self):
			"""A real file to act as the current view, plus a sibling."""
			tmp = tempfile.TemporaryDirectory()
			self.addCleanup(tmp.cleanup)
			self.file_path = os.path.join(tmp.name, "cust_notes.txt")
			self.other_path = os.path.join(tmp.name, "other.txt")
			for p in (self.file_path, self.other_path):
				with open(p, "w") as f:
					f.write("one\ntwo\n")
			self._saved = (_mock_sublime.get_clipboard, _mock_sublime.load_settings)
			self.addCleanup(self._restore)

		def _restore(self):
			"""Put the module-level sublime stubs back."""
			_mock_sublime.get_clipboard, _mock_sublime.load_settings = self._saved

		class _Sel(list):
			"""Selection list with the ``add`` paste_relative_path calls."""

			def add(self, region):
				"""Append ``region`` to the selection."""
				self.append(region)

		def _paste(self, clip, **settings):
			"""Run paste_relative_path into an empty view of ``self.file_path``; return the buffer."""
			_mock_sublime.get_clipboard = lambda size_limit=None: clip
			_mock_sublime.load_settings = lambda name: _MockSettings(dict(_DEFAULT_SETTINGS, **settings))
			view = MockView("")
			view._file_name = self.file_path
			view._selections = self._Sel(view._selections)

			def replace(edit, region, text):
				view.text = view.text[: region.begin()] + text + view.text[region.end() :]

			view.replace = replace
			open_url.PasteRelativePathCommand(view).run(None)
			return view.text

		def _dispatch(self, text, cursor):
			"""Run open_url over ``text`` in a view of ``self.file_path``; capture the action."""
			view = MockView(text)
			view._file_name = self.file_path
			view._window = MockWindow(project_data=None)
			cmd = OpenUrlCommand(view)
			cmd.config = dict(_DEFAULT_SETTINGS)
			got = {}
			cmd.file_action = lambda p, m, u, location=None: got.update(kind="file", path=p, loc=location)
			cmd.folder_action = lambda p, m, u: got.update(kind="folder", path=p)
			cmd.other_action = lambda *a, **k: got.update(kind="other")
			cmd.open_tab = lambda u: got.update(kind="web", path=u)
			cmd.modify_or_search_action = lambda u: got.update(kind="search", path=u)
			view.set_cursor(cursor)
			cmd.run(None)
			return got

		def test_paste_same_file_regex_link(self):
			"""A copied deep link into this file pastes as ``.`` plus the suffix."""
			out = self._paste("`%s:503:/^\\s*2026-10-27/`" % self.file_path)
			self.assertEqual(out, "`.:503:/^\\s*2026-10-27/`")

		def test_paste_same_file_line_only(self):
			"""Line-number links shorten too."""
			self.assertEqual(self._paste(self.file_path + ":42"), "`.:42`")

		def test_paste_same_file_bare_path_keeps_name(self):
			"""No suffix: ``.`` would mean the folder, so the filename stays."""
			self.assertEqual(self._paste(self.file_path), "cust_notes.txt")

		def test_paste_other_file_keeps_path(self):
			"""A link into a sibling file is unchanged."""
			self.assertEqual(self._paste(self.other_path + ":42"), "`other.txt:42`")

		def test_paste_setting_off(self):
			"""paste_same_file_dot_link: false restores the full relative path."""
			self.assertEqual(self._paste(self.file_path + ":42", paste_same_file_dot_link=False), "`cust_notes.txt:42`")

		def test_open_dot_regex_link(self):
			"""``.:N:/re/`` opens the current file at that location, even with spaces in the body."""
			got = self._dispatch("see `.:2:/^two now/` here", 8)
			self.assertEqual(got.get("kind"), "file")
			self.assertEqual(got.get("path"), self.file_path)
			self.assertEqual(got.get("loc"), {"type": "regex", "value": "^two now", "line": 2})

		def test_open_dot_line_link(self):
			"""``.:N`` opens the current file at line N."""
			got = self._dispatch("see .:2 here", 5)
			self.assertEqual((got.get("kind"), got.get("path"), got.get("loc")), ("file", self.file_path, {"type": "line", "value": 2}))

		def test_open_dot_search_link(self):
			"""``.:"text"`` searches the current file."""
			got = self._dispatch('see .:"two" here', 6)
			self.assertEqual((got.get("kind"), got.get("path"), got.get("loc")), ("file", self.file_path, {"type": "search", "value": "two", "line": None}))

		def test_bare_dot_is_still_the_folder(self):
			"""A ``.`` with no suffix keeps meaning the current folder."""
			got = self._dispatch("see . here", 4)
			self.assertEqual(got.get("kind"), "folder")

	class TestAssignmentSide(unittest.TestCase):
		"""``KEY=path`` — the side of ``=`` under the cursor, when only it resolves."""

		def setUp(self):
			"""A real file to sit on the right of the ``=``."""
			tmp = tempfile.TemporaryDirectory()
			self.addCleanup(tmp.cleanup)
			self.path = os.path.join(tmp.name, "netlog")
			with open(self.path, "w") as f:
				f.write("#!/bin/sh\n")

		def test_alias_value_from_every_column(self):
			"""Any column in the value selects just the path."""
			text = "alias netlog=" + self.path
			for col in range(text.index("=") + 1, len(text) + 1):
				with self.subTest(col=col):
					self.assertEqual(_expand(text, col), self.path)

		def test_reported_alias_line(self):
			"""The reported case: col 17 of ``alias netlog=~/...`` selects the ``~/`` path."""
			saved = os.environ.get("HOME")
			self.addCleanup(lambda: os.environ.__setitem__("HOME", saved) if saved is not None else os.environ.pop("HOME", None))
			os.environ["HOME"] = os.path.dirname(self.path)
			text = "alias netlog=~/netlog"
			self.assertEqual(_expand(text, 17), "~/netlog")

		def test_long_option(self):
			"""``--config=path`` narrows to the path."""
			self.assertEqual(_expand("run --config=%s now" % self.path, 20), self.path)

		def test_key_side_stays_whole(self):
			"""Cursor on the unresolvable key keeps the whole token."""
			text = "alias netlog=" + self.path
			self.assertEqual(_expand(text, 8), "netlog=" + self.path)

		def test_query_string_untouched(self):
			"""A bare-domain URL with a query keeps its ``=``."""
			self.assertEqual(_expand("coad.net/x?a=b", 13), "coad.net/x?a=b")

	class TestSystemOpenThisFile(unittest.TestCase):
		"""system_open_this_file: path under the cursor wins, else the view's own file."""

		def setUp(self):
			"""Create a real target file and stub out the OS opener."""
			import tempfile
			self.dir = tempfile.mkdtemp()
			self.target = os.path.join(self.dir, "incongruence_2026-10-25.md")
			open(self.target, "w").close()
			self.opened = []
			self._saved = open_url.system_open
			open_url.system_open = self.opened.append

		def tearDown(self):
			"""Restore the real opener."""
			open_url.system_open = self._saved

		def _run(self, text, pos, file_name="/tmp/gtd.txt"):
			"""Run the command over ``text`` with the cursor at ``pos``; return what was opened."""
			view = MockView(text, pos)
			view._file_name = file_name
			view._window = MockWindow(project_data=None)
			open_url.SystemOpenThisFileCommand(view).run()
			return self.opened

		def test_indented_path_under_cursor(self):
			"""Cursor inside a tab-indented path opens that path, not the current file."""
			self.assertEqual(self._run("\t\t%s\n" % self.target, 12), [self.target])

		def test_deep_link_opens_path_part(self):
			"""A ``path:LINE`` token opens the file part."""
			self.assertEqual(self._run("see %s:3 here" % self.target, 6), [self.target])

		def test_prose_falls_back_to_current_file(self):
			"""No path under the cursor opens the view's own file."""
			self.assertEqual(self._run("just some words", 6), ["/tmp/gtd.txt"])

		def test_missing_path_falls_back_to_current_file(self):
			"""A path-shaped token that doesn't exist falls back too."""
			self.assertEqual(self._run("/nope/not/here.md", 4), ["/tmp/gtd.txt"])

		def test_unsaved_view_no_path_opens_nothing(self):
			"""Unsaved view with nothing under the cursor opens nothing."""
			self.assertEqual(self._run("words", 2, file_name=None), [])

if __name__ == "__main__":
	unittest.main(verbosity=2)
