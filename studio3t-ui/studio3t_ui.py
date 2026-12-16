#!/usr/bin/env python3
"""Control the windows of a running Studio 3T from the command line, and nothing else.

Each click, type, key or scroll reports what Studio 3T logged during that step and can save
screenshots. Windows only, standard library only. See README.md for usage and limits.
"""
import argparse
import ctypes
import datetime
import os
import re
import struct
import sys
import time
import uuid
import zlib
from ctypes import wintypes
from pathlib import Path

INPUT_ACTIONS = ("click", "type", "key", "scroll")
KEYS = {"enter": 0x0D, "escape": 0x1B, "tab": 0x09, "up": 0x26, "down": 0x28,
        "left": 0x25, "right": 0x27, "home": 0x24, "end": 0x23}
EXTENDED_KEYS = {"up", "down", "left", "right", "home", "end"}
DESTRUCTIVE = re.compile(
    r"\b(delete|drop|remove|clear|discard|overwrite|revoke|kill|shut\s*down|uninstall|reset)\b", re.I)
MIN_SHOT_WIDTH = 500  # skips tooltips and other small helper windows

user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
ole32 = ctypes.OleDLL("ole32")
oleaut32 = ctypes.WinDLL("oleaut32")


class UiError(Exception):
    """A refused or impossible action."""


# ---------------------------------------------------------------- Win32

class MouseInput(ctypes.Structure):
    _fields_ = [("dx", wintypes.LONG), ("dy", wintypes.LONG), ("data", wintypes.DWORD),
                ("flags", wintypes.DWORD), ("time", wintypes.DWORD), ("extra", ctypes.c_size_t)]


class KeyInput(ctypes.Structure):
    _fields_ = [("vk", wintypes.WORD), ("scan", wintypes.WORD), ("flags", wintypes.DWORD),
                ("time", wintypes.DWORD), ("extra", ctypes.c_size_t)]


class InputUnion(ctypes.Union):
    _fields_ = [("mouse", MouseInput), ("key", KeyInput)]


class Input(ctypes.Structure):
    _fields_ = [("type", wintypes.DWORD), ("u", InputUnion)]


class BitmapInfoHeader(ctypes.Structure):
    _fields_ = [("size", wintypes.DWORD), ("width", wintypes.LONG), ("height", wintypes.LONG),
                ("planes", wintypes.WORD), ("bits", wintypes.WORD), ("compression", wintypes.DWORD),
                ("image_size", wintypes.DWORD), ("xppm", wintypes.LONG), ("yppm", wintypes.LONG),
                ("used", wintypes.DWORD), ("important", wintypes.DWORD)]


EnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


def declare(function, result, *arguments):
    function.restype = result
    function.argtypes = arguments


declare(user32.EnumWindows, wintypes.BOOL, EnumProc, wintypes.LPARAM)
declare(user32.IsWindowVisible, wintypes.BOOL, wintypes.HWND)
declare(user32.IsIconic, wintypes.BOOL, wintypes.HWND)
declare(user32.GetWindowThreadProcessId, wintypes.DWORD, wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
declare(user32.GetWindowTextW, ctypes.c_int, wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
declare(user32.GetClassNameW, ctypes.c_int, wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
declare(user32.GetWindowRect, wintypes.BOOL, wintypes.HWND, ctypes.POINTER(wintypes.RECT))
declare(user32.GetForegroundWindow, wintypes.HWND)
declare(user32.SetForegroundWindow, wintypes.BOOL, wintypes.HWND)
declare(user32.WindowFromPoint, wintypes.HWND, wintypes.POINT)
declare(user32.SetCursorPos, wintypes.BOOL, ctypes.c_int, ctypes.c_int)
declare(user32.SendInput, wintypes.UINT, wintypes.UINT, ctypes.POINTER(Input), ctypes.c_int)
declare(user32.PrintWindow, wintypes.BOOL, wintypes.HWND, wintypes.HDC, wintypes.UINT)
declare(user32.GetDC, wintypes.HDC, wintypes.HWND)
declare(user32.ReleaseDC, ctypes.c_int, wintypes.HWND, wintypes.HDC)
declare(gdi32.CreateCompatibleDC, wintypes.HDC, wintypes.HDC)
declare(gdi32.CreateCompatibleBitmap, wintypes.HBITMAP, wintypes.HDC, ctypes.c_int, ctypes.c_int)
declare(gdi32.SelectObject, wintypes.HGDIOBJ, wintypes.HDC, wintypes.HGDIOBJ)
declare(gdi32.DeleteObject, wintypes.BOOL, wintypes.HGDIOBJ)
declare(gdi32.DeleteDC, wintypes.BOOL, wintypes.HDC)
declare(gdi32.GetDIBits, ctypes.c_int, wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT,
        ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT)
declare(kernel32.OpenProcess, wintypes.HANDLE, wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
declare(kernel32.CloseHandle, wintypes.BOOL, wintypes.HANDLE)
declare(kernel32.QueryFullProcessImageNameW, wintypes.BOOL, wintypes.HANDLE, wintypes.DWORD,
        wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD))


def pid_of(hwnd):
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    return pid.value


def text_of(function, hwnd):
    buffer = ctypes.create_unicode_buffer(512)
    function(hwnd, buffer, 512)
    return buffer.value


def title_of(hwnd):
    return text_of(user32.GetWindowTextW, hwnd)


def bounds_of(hwnd):
    if user32.IsIconic(hwnd):
        raise UiError("The window is minimized. Restore it first.")
    rect = wintypes.RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        raise UiError("The window is no longer there")
    return rect


def executable_of(pid):
    handle = kernel32.OpenProcess(0x1000, False, pid)
    if not handle:
        return ""
    try:
        size = wintypes.DWORD(1024)
        buffer = ctypes.create_unicode_buffer(size.value)
        found = kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size))
        return os.path.basename(buffer.value) if found else ""
    finally:
        kernel32.CloseHandle(handle)


def visible_windows():
    found = []

    def collect(hwnd, _):
        rect = wintypes.RECT()
        if user32.IsWindowVisible(hwnd) and user32.GetWindowRect(hwnd, ctypes.byref(rect)) \
                and rect.right - rect.left > 20 and rect.bottom - rect.top > 20:
            found.append(hwnd)
        return True

    user32.EnumWindows(EnumProc(collect), 0)
    return found


def send_input(item):
    if user32.SendInput(1, ctypes.byref(item), ctypes.sizeof(Input)) != 1:
        raise UiError("Windows refused the input")


def send_mouse(flags, data=0):
    item = Input(type=0)
    item.u.mouse = MouseInput(0, 0, data & 0xFFFFFFFF, flags, 0, 0)
    send_input(item)


def send_key(vk=0, scan=0, flags=0):
    for release in (0, 2):
        item = Input(type=1)
        item.u.key = KeyInput(vk, scan, flags | release, 0, 0)
        send_input(item)


# ---------------------------------------------------------------- UI Automation

class Element:
    """The few IUIAutomationElement members this script needs, called through the COM vtable."""

    def __init__(self, pointer):
        self.pointer = pointer

    def __del__(self):
        if self.pointer:
            com_call(self.pointer, 2, (), restype=ctypes.c_ulong)
            self.pointer = None

    def _get(self, index, kind):
        value = kind()
        com_call(self.pointer, index, (ctypes.POINTER(kind),), ctypes.byref(value))
        return value

    @property
    def pid(self):
        return self._get(20, ctypes.c_int).value

    @property
    def name(self):
        value = self._get(23, ctypes.c_void_p)
        if not value.value:
            return ""
        try:
            return ctypes.wstring_at(value.value)
        finally:
            oleaut32.SysFreeString(value)

    @property
    def control_type(self):
        number = self._get(21, ctypes.c_int).value
        return CONTROL_TYPES.get(number, str(number))

    @property
    def is_password(self):
        return bool(self._get(35, wintypes.BOOL).value)

    @property
    def is_offscreen(self):
        return bool(self._get(38, wintypes.BOOL).value)

    @property
    def rect(self):
        return self._get(43, wintypes.RECT)


CONTROL_TYPES = {50000: "Button", 50002: "CheckBox", 50003: "ComboBox", 50004: "Edit", 50005: "Hyperlink",
                 50007: "ListItem", 50008: "List", 50009: "Menu", 50011: "MenuItem", 50018: "Tab",
                 50019: "TabItem", 50020: "Text", 50021: "ToolBar", 50023: "Tree", 50024: "TreeItem",
                 50026: "Group", 50030: "Document", 50031: "SplitButton", 50032: "Window", 50033: "Pane", 50038: "Separator"}


def com_call(pointer, index, argtypes, *arguments, restype=ctypes.HRESULT):
    table = ctypes.cast(pointer, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
    return ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)(table[index])(pointer, *arguments)


class Automation:
    def __init__(self):
        ole32.CoInitializeEx(None, 0)
        self.pointer = ctypes.c_void_p()
        class_id = uuid.UUID("ff48dba4-60ef-4201-aa87-54103eef594e").bytes_le
        interface_id = uuid.UUID("30cbe57d-d9d0-452a-ab13-7ac5ac4825ee").bytes_le
        ole32.CoCreateInstance(class_id, None, 1, interface_id, ctypes.byref(self.pointer))

    def _element(self, index, argtypes, *arguments):
        result = ctypes.c_void_p()
        com_call(self.pointer, index, (*argtypes, ctypes.POINTER(ctypes.c_void_p)),
                 *arguments, ctypes.byref(result))
        if not result.value:
            raise UiError("No UI element was found there")
        return Element(result)

    def from_window(self, hwnd):
        return self._element(6, (wintypes.HWND,), hwnd)

    def from_point(self, x, y):
        return self._element(7, (wintypes.POINT,), wintypes.POINT(x, y))

    def focused(self):
        return self._element(8, ())

    def named_controls(self, hwnd):
        root = self.from_window(hwnd)  # kept in a variable: it is released as soon as nothing refers to it
        condition, array, count = ctypes.c_void_p(), ctypes.c_void_p(), ctypes.c_int()
        com_call(self.pointer, 21, (ctypes.POINTER(ctypes.c_void_p),), ctypes.byref(condition))
        try:
            com_call(root.pointer, 6,
                     (ctypes.c_int, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)),
                     4, condition, ctypes.byref(array))
            com_call(array, 3, (ctypes.POINTER(ctypes.c_int),), ctypes.byref(count))
            for index in range(count.value):
                item = ctypes.c_void_p()
                com_call(array, 4, (ctypes.c_int, ctypes.POINTER(ctypes.c_void_p)), index, ctypes.byref(item))
                element = Element(item)
                try:
                    if element.name and not element.is_offscreen:
                        yield element
                except OSError:
                    continue  # the control disappeared while the window was being read
        finally:
            for pointer in (array, condition):
                if pointer.value:
                    com_call(pointer, 2, (), restype=ctypes.c_ulong)


# ---------------------------------------------------------------- Screenshots

def save_window_image(hwnd, path):
    rect = bounds_of(hwnd)
    width, height = rect.right - rect.left, rect.bottom - rect.top
    screen = user32.GetDC(None)
    memory = gdi32.CreateCompatibleDC(screen)
    bitmap = gdi32.CreateCompatibleBitmap(screen, width, height)
    previous = gdi32.SelectObject(memory, bitmap)
    try:
        if not user32.PrintWindow(hwnd, memory, 2):
            raise UiError("The window could not be captured")
        gdi32.SelectObject(memory, previous)
        header = BitmapInfoHeader(ctypes.sizeof(BitmapInfoHeader), width, -height, 1, 32)
        pixels = ctypes.create_string_buffer(width * height * 4)
        if gdi32.GetDIBits(memory, bitmap, 0, height, pixels, ctypes.byref(header), 0) != height:
            raise UiError("The captured picture could not be read")
    finally:
        gdi32.DeleteObject(bitmap)
        gdi32.DeleteDC(memory)
        user32.ReleaseDC(None, screen)
    Path(path).write_bytes(to_png(pixels.raw, width, height))
    return f"{width}x{height}"


def to_png(bgra, width, height):
    rgb = bytearray(width * height * 3)
    rgb[0::3], rgb[1::3], rgb[2::3] = bgra[2::4], bgra[1::4], bgra[0::4]
    row = width * 3
    lines = b"".join(b"\0" + rgb[start:start + row] for start in range(0, len(rgb), row))

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(lines, 6)) + chunk(b"IEND", b""))


# ---------------------------------------------------------------- Studio 3T log

ENTRY_START = re.compile(r"(?m)^(?=\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d[+-]\d{4} \[)")
ENTRY = re.compile(r"(\S+) \[(.*?)\] (\S+)\(\)\r?\n(\w+): ?(.*)", re.S)
AI_ANSWER = re.compile(r'Response\.aiMessage: AiMessage \{ text = "(.*?)", thinking = ', re.S)
AI_CALL = re.compile(
    r'ToolExecutionRequest \{ id = "([^"]*)", name = "([^"]*)", arguments = "(.*?)" \}(?=, ToolExecutionRequest|\])',
    re.S)
AI_RESULT = re.compile(
    r"ToolExecutionResultMessage\{id='([^']*)', toolName='([^']*)', "
    r'contents=\[TextContent \{ text = "(.*?)" \}\], isError=', re.S)
SECRETS = (
    (re.compile(r'://[^@\s/"]+@'), "://<hidden>@"),
    (re.compile(r"(?i)(bearer\s+)[\w.\-~+/=]+"), r"\1<hidden>"),
    (re.compile(r"""(?i)((?:api[-_ ]?key|authorization|password|passphrase|secret|token|cookie|licen[cs]e[-_ ]?key)"""
                r"""\\?["']?\s*[:=]\s*\\?["']?)(?!bearer)[^\s"',}\\]{6,}"""), r"\1<hidden>"),
    (re.compile(r"\beyJ[\w.\-]{20,}|\bsk-[\w\-]{10,}"), "<hidden>"),
)


def hide_secrets(text):
    for pattern, replacement in SECRETS:
        text = pattern.sub(replacement, text)
    return text


def find_log():
    """The log.txt written last: Studio 3T uses a different ~/.3T* folder for some editions and modes."""
    logs = [path for path in Path.home().glob(".3T*/log.txt") if path.is_file()]
    if not logs:
        raise UiError("No ~/.3T*/log.txt was found. Give its path with --log.")
    return max(logs, key=lambda path: path.stat().st_mtime)


class LogWatch:
    """Reads what is added to the log after this object is created, also across a log rotation."""

    def __init__(self, path):
        self.path = Path(path)
        with open(self.path, "rb") as log:
            status = os.fstat(log.fileno())
        self.file_id, self.offset = status.st_ino, status.st_size

    def added(self):
        parts = []
        # log.txt is renamed to log.0.txt, log.0.txt to log.1.txt and so on.
        for path in [self.path] + [self.path.with_name(f"log.{number}.txt") for number in range(10)]:
            try:
                with open(path, "rb") as log:
                    if os.fstat(log.fileno()).st_ino == self.file_id:
                        log.seek(self.offset)
                        parts.append(log.read())
                        return b"".join(reversed(parts)).decode("utf-8", "replace")
                    parts.append(log.read())
            except FileNotFoundError:
                break
        raise UiError("The log was replaced during the step, so its changes are unknown")

    def wait(self, settle, timeout, awaited):
        """Waits until awaited(text) is true, if given, and then until nothing was logged for `settle` seconds."""
        start = quiet_since = time.monotonic()
        text, matched = self.added(), awaited is None
        while time.monotonic() - start < timeout:
            matched = matched or bool(awaited(text))
            if matched and time.monotonic() - quiet_since >= settle:
                break
            time.sleep(0.25)
            latest = self.added()
            if len(latest) != len(text):
                text, quiet_since = latest, time.monotonic()
        return text, matched


def shorten(text, limit):
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit] + "..."


def log_entries(text):
    return [match for match in map(ENTRY.match, ENTRY_START.split(text)) if match]


def ai_answer(entry):
    """The AI Helper's final answer in this entry. The generated conversation title is not an answer."""
    found = AI_ANSWER.search(entry.group(5))
    return found.group(1) if found and "title" not in entry.group(2).lower() else None


def has_ai_answer(text):
    return any(ai_answer(entry) is not None for entry in log_entries(text))


def log_report(text):
    entries = log_entries(text)
    levels = {}
    problems, ai_lines, calls = [], [], set()
    for entry in entries:
        when, _, source, level, message = entry.groups()
        levels[level] = levels.get(level, 0) + 1
        clock, short_source = when[11:19], ".".join(source.split(".")[-2:])
        if level in ("ERROR", "WARNING"):
            problems.append(f"  {level} {clock} {short_source}: {shorten(message.splitlines()[0] if message else '', 300)}")
        if "Response.aiMessage:" in message:
            for call_id, name, arguments in AI_CALL.findall(message):
                calls.add(call_id)
                ai_lines.append(f"  {clock} AI calls {name} {shorten(arguments, 300)}")
            answer = ai_answer(entry)
            if answer is not None:
                ai_lines.append(f"  {clock} AI answers: {shorten(answer, 400)}")
        else:
            # Every request repeats the whole conversation, so each result is reported once.
            for call_id, name, result in AI_RESULT.findall(message):
                if call_id in calls:
                    calls.discard(call_id)
                    ai_lines.append(f"  {clock} {name} returned: {shorten(result, 300)}")
    counts = ", ".join(f"{count} {level}" for level, count in sorted(levels.items())) or "nothing"
    lines = [f"log: {counts}"]
    if problems:
        lines += ["log problems:"] + problems
    if ai_lines:
        lines += ["AI Helper:"] + ai_lines
    return hide_secrets("\n".join(lines))


# ---------------------------------------------------------------- Actions

class Session:
    def __init__(self, options):
        self.options = options
        self.automation = Automation()
        self.pid = self.find_app()

    def find_app(self):
        allowed = {name.strip().lower() for name in self.options.exe.split(",")}
        pids = {pid_of(hwnd) for hwnd in visible_windows()
                if title_of(hwnd).startswith("Studio 3T")
                and text_of(user32.GetClassNameW, hwnd).startswith("SWT_Window")}
        pids = {pid for pid in pids if executable_of(pid).lower() in allowed}
        if len(pids) != 1:
            raise UiError(f"Expected one running Studio 3T ({self.options.exe}), found {len(pids)}")
        return pids.pop()

    def windows(self):
        return [hwnd for hwnd in visible_windows() if pid_of(hwnd) == self.pid]

    def target(self):
        windows = self.windows()
        if self.options.window:
            if self.options.window not in windows:
                raise UiError(f"Window {self.options.window} is not a visible Studio 3T window")
            return self.options.window
        return next(hwnd for hwnd in windows if title_of(hwnd).startswith("Studio 3T"))

    def log_action(self, message):
        with open(Path(__file__).with_name("studio3t-ui.log"), "a", encoding="utf-8") as log:
            log.write(f"{datetime.datetime.now():%Y-%m-%d %H:%M:%S} {message}\n")
        print(message)

    def check_foreground(self):
        if pid_of(user32.GetForegroundWindow()) != self.pid:
            raise UiError("Refused: Studio 3T is not the active window. Click its window once, then retry.")

    def check_focus(self):
        self.check_foreground()
        focused = self.automation.focused()
        if focused.pid != self.pid:
            raise UiError("Refused: the focus is not in Studio 3T")
        if focused.is_password:
            raise UiError("Refused: the focus is in a password field")

    def activate(self, hwnd):
        user32.SetForegroundWindow(hwnd)
        time.sleep(0.25)
        self.check_foreground()

    def move_to(self, x, y):
        if pid_of(user32.WindowFromPoint(wintypes.POINT(x, y))) != self.pid:
            raise UiError("Refused: that point is not in a Studio 3T window")
        user32.SetCursorPos(x, y)
        time.sleep(0.08)

    def point(self, hwnd):
        options, rect = self.options, bounds_of(hwnd)
        if getattr(options, "name", None):
            hits = [item.rect for item in self.automation.named_controls(hwnd) if item.name == options.name]
            if len(hits) != 1:
                raise UiError(f"Expected one control named '{options.name}', found {len(hits)}")
            return (hits[0].left + hits[0].right) // 2, (hits[0].top + hits[0].bottom) // 2
        if options.x is None or options.y is None:
            raise UiError("Give -x and -y" + (", or --name" if options.action == "click" else ""))
        return rect.left + options.x, rect.top + options.y

    def click(self, hwnd):
        x, y = self.point(hwnd)
        self.activate(hwnd)
        self.move_to(x, y)
        label = self.automation.from_point(x, y).name
        if DESTRUCTIVE.search(label) and not self.options.force:
            raise UiError(f"Refused: '{label}' looks destructive. Use --force only after checking it.")
        down, up = (0x8, 0x10) if self.options.right else (0x2, 0x4)
        for _ in range(2 if self.options.double else 1):
            send_mouse(down)
            send_mouse(up)
        rect = bounds_of(hwnd) if hwnd in self.windows() else None
        where = f"x={x - rect.left} y={y - rect.top}" if rect else f"screen x={x} y={y}"
        self.log_action(f"click {where} name='{hide_secrets(shorten(label, 80))}'")

    def type(self, hwnd):
        self.activate(hwnd)
        for unit in struct.iter_unpack("<H", self.options.text.encode("utf-16-le")):
            self.check_focus()
            send_key(scan=unit[0], flags=4)
        self.log_action(f"type {len(self.options.text)} characters")

    def key(self, hwnd):
        self.activate(hwnd)
        self.check_focus()
        send_key(vk=KEYS[self.options.key], flags=1 if self.options.key in EXTENDED_KEYS else 0)
        self.log_action(f"key {self.options.key}")

    def scroll(self, hwnd):
        x, y = self.point(hwnd)
        self.activate(hwnd)
        self.move_to(x, y)
        send_mouse(0x800, self.options.ticks * 120)
        self.log_action(f"scroll {self.options.ticks}")

    def list_windows(self):
        for hwnd in self.windows():
            if not user32.IsIconic(hwnd):
                rect = bounds_of(hwnd)
                print(f"{hwnd} | {rect.right - rect.left}x{rect.bottom - rect.top} | {title_of(hwnd)}")

    def snapshot(self):
        hwnd = self.target()
        origin = bounds_of(hwnd)
        for item in self.automation.named_controls(hwnd):
            rect = item.rect
            print(f"{item.control_type} | {' '.join(item.name.split())} | x={rect.left - origin.left} "
                  f"y={rect.top - origin.top} w={rect.right - rect.left} h={rect.bottom - rect.top}")

    def step(self):
        """Runs one input action, then reports the log changes and saves the evidence asked for."""
        options = self.options
        watch = None if options.no_log else LogWatch(options.log or find_log())
        getattr(self, options.action)(self.target())
        # The action has happened, so a reporting problem is shown but does not fail the step.
        number = next_number(options.shots) if options.shots else 0
        try:
            if watch:
                self.report_log(watch, number)
        except (UiError, OSError) as error:
            print(f"WARNING: the step was done, but the log report failed: {error}", file=sys.stderr)
        try:
            if options.shots:
                self.save_shots(number)
        except (UiError, OSError) as error:
            print(f"WARNING: the step was done, but the screenshot failed: {error}", file=sys.stderr)

    def report_log(self, watch, number):
        options = self.options
        awaited = None
        if options.wait_answer:
            awaited = has_ai_answer
        elif options.wait_for:
            awaited = options.wait_for.search
        text, matched = watch.wait(options.settle, options.timeout, awaited)
        if not matched:
            print(f"WARNING: the awaited log text did not appear within {options.timeout:g} s", file=sys.stderr)
        print(log_report(text))
        if options.shots and text:
            path = Path(options.shots) / f"{number:03d}-{options.action}.log"
            path.write_text(hide_secrets(text), encoding="utf-8", newline="")
            print(f"log saved: {path}")

    def save_shots(self, number):
        time.sleep(0.7)
        part = 0
        for hwnd in self.windows():
            if user32.IsIconic(hwnd):
                continue
            rect = bounds_of(hwnd)
            if rect.right - rect.left >= MIN_SHOT_WIDTH:
                part += 1
                path = Path(self.options.shots) / f"{number:03d}-{self.options.action}-{part}.png"
                save_window_image(hwnd, path)
                print(f"screenshot: {path}")


def next_number(folder):
    Path(folder).mkdir(parents=True, exist_ok=True)
    used = [int(path.name[:3]) for path in Path(folder).iterdir() if re.match(r"\d{3}-", path.name)]
    return max(used, default=0) + 1


def valid_regex(text):
    try:
        return re.compile(text)
    except re.error as error:
        raise argparse.ArgumentTypeError(f"not a valid regular expression: {error}")


def parse_arguments(arguments=None):
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--window", type=int, help="window handle from 'windows' (default: the main window)")
    common.add_argument("--exe", default="java.exe,javaw.exe",
                        help="allowed process names, comma separated (default: %(default)s)")
    step = argparse.ArgumentParser(add_help=False)
    step.add_argument("--shots", metavar="DIR", help="save screenshots and the log changes of the step here")
    step.add_argument("--log", help="path of log.txt (default: the ~/.3T*/log.txt written last)")
    step.add_argument("--no-log", action="store_true", help="do not report log changes")
    step.add_argument("--settle", type=float, default=1.0, help="seconds without new log text that end the step")
    step.add_argument("--timeout", type=float, default=15.0, help="longest wait for the log, in seconds")
    waiting = step.add_mutually_exclusive_group()
    waiting.add_argument("--wait-for", metavar="REGEX", type=valid_regex, help="wait until this appears in the log")
    waiting.add_argument("--wait-answer", action="store_true", help="wait until the AI Helper has answered")

    parser = argparse.ArgumentParser(description="Control the windows of a running Studio 3T, and nothing else.")
    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("windows", parents=[common], help="list the Studio 3T windows")
    actions.add_parser("snapshot", parents=[common], help="list the named controls and their positions")
    shot = actions.add_parser("screenshot", parents=[common], help="save a picture of one window")
    shot.add_argument("--out", required=True)
    click = actions.add_parser("click", parents=[common, step], help="click a control or a position")
    click.add_argument("--name")
    click.add_argument("--double", action="store_true")
    click.add_argument("--right", action="store_true")
    click.add_argument("--force", action="store_true", help="allow a control with a destructive name")
    typing = actions.add_parser("type", parents=[common, step], help="type text into the focused control")
    typing.add_argument("--text", required=True)
    key = actions.add_parser("key", parents=[common, step], help="press one key")
    key.add_argument("key", choices=sorted(KEYS))
    scroll = actions.add_parser("scroll", parents=[common, step], help="turn the mouse wheel")
    scroll.add_argument("--ticks", type=int, default=-3, help="negative scrolls down")
    for positioned in (click, scroll):
        positioned.add_argument("-x", type=int, help="pixels from the left of the window screenshot")
        positioned.add_argument("-y", type=int, help="pixels from the top of the window screenshot")
    return parser.parse_args(arguments)


def main():
    if sys.platform != "win32":
        sys.exit("This script works on Windows only")
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    options = parse_arguments()
    user32.SetProcessDPIAware()
    try:
        session = Session(options)
        if options.action in INPUT_ACTIONS:
            session.step()
        elif options.action == "windows":
            session.list_windows()
        elif options.action == "snapshot":
            session.snapshot()
        else:
            print(f"screenshot {save_window_image(session.target(), options.out)} {options.out}")
    except (UiError, OSError) as error:
        sys.exit(str(error))


if __name__ == "__main__":
    main()
