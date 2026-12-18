import ctypes

import pytest

from stt_app.hotkey import (
    MOD_ALT,
    MOD_CONTROL,
    MOD_NOREPEAT,
    MOD_SHIFT,
    PBT_APMRESUMEAUTOMATIC,
    VK_RMENU,
    WM_HOTKEY,
    WM_POWERBROADCAST,
    HotkeyManager,
    HotkeyRegistrationError,
    QtHotkeyEventFilter,
    QtPowerResumeEventFilter,
    message_time_not_after,
    parse_hotkey,
)


class FakeWin32HotkeyApi:
    def __init__(self, register_ok=True, unregister_ok=True, last_error=0):
        self.register_ok = register_ok
        self.unregister_ok = unregister_ok
        self.last_error = last_error
        self.register_calls = []
        self.unregister_calls = []
        self.down_keys: set[int] = set()

    def register_hotkey(self, hwnd, hotkey_id, modifiers, virtual_key):
        self.register_calls.append((hwnd, hotkey_id, modifiers, virtual_key))
        return self.register_ok

    def unregister_hotkey(self, hwnd, hotkey_id):
        self.unregister_calls.append((hwnd, hotkey_id))
        return self.unregister_ok

    def get_last_error(self):
        return self.last_error

    def is_key_down(self, virtual_key):
        return int(virtual_key) in self.down_keys


def test_parse_hotkey_ctrl_alt_space():
    modifiers, vk = parse_hotkey("Ctrl+Alt+Space")

    assert modifiers & MOD_CONTROL
    assert modifiers & MOD_ALT
    assert modifiers & MOD_NOREPEAT
    assert vk == 0x20


def test_parse_hotkey_rejects_a_modifier_as_the_key():
    """RegisterHotKey matches the modifier state exactly, and pressing a
    modifier raises its own modifier bit. "Ctrl+Win+LShift" registers
    Ctrl+Win + key LSHIFT while the real keystroke reports Ctrl+Win+Shift, so
    it can never fire — and registration *succeeds*, so the app reported a
    working hotkey that silently did nothing."""
    for combination in ("Ctrl+Win+LShift", "Ctrl+Alt+RShift", "Ctrl+Shift+LCtrl"):
        with pytest.raises(ValueError, match="modifier"):
            parse_hotkey(combination)
    # Names the key map does not know are rejected too, just with the
    # unknown-key message.
    with pytest.raises(ValueError):
        parse_hotkey("Alt+Shift+LWin")


def test_parse_hotkey_accepts_every_shipped_fallback():
    from stt_app.config import FALLBACK_HOTKEYS

    for combination in FALLBACK_HOTKEYS:
        modifiers, vk = parse_hotkey(combination)
        assert modifiers & MOD_NOREPEAT
        assert vk not in {0x10, 0x11, 0x12, 0x5B, 0x5C, 0xA0, 0xA1, 0xA2, 0xA3}


def test_parse_hotkey_without_modifier_raises():
    with pytest.raises(ValueError):
        parse_hotkey("LShift")


def test_register_unregister_calls_win32_api():
    api = FakeWin32HotkeyApi()
    manager = HotkeyManager(api=api, hotkey_id=42)

    manager.register("Ctrl+Alt+Space")

    assert manager.is_registered is True
    assert api.register_calls == [
        (None, 42, MOD_CONTROL | MOD_ALT | MOD_NOREPEAT, 0x20)
    ]

    manager.unregister()

    assert manager.is_registered is False
    assert api.unregister_calls == [(None, 42)]


def test_register_raises_on_failure():
    api = FakeWin32HotkeyApi(register_ok=False, last_error=1409)
    manager = HotkeyManager(api=api, hotkey_id=99)

    with pytest.raises(HotkeyRegistrationError) as error:
        manager.register("Ctrl+Alt+Space")
    assert "1409" in str(error.value)


def test_re_register_unregisters_previous_first():
    api = FakeWin32HotkeyApi()
    manager = HotkeyManager(api=api, hotkey_id=7)

    manager.register("Ctrl+Alt+Space")
    manager.register("Ctrl+Shift+A")

    assert api.unregister_calls == [(None, 7)]
    assert len(api.register_calls) == 2


def test_failed_unregister_preserves_registration_state_and_blocks_replacement():
    api = FakeWin32HotkeyApi(unregister_ok=False, last_error=5)
    manager = HotkeyManager(api=api, hotkey_id=7)
    manager.register("Ctrl+Alt+Space")

    with pytest.raises(HotkeyRegistrationError, match="error code: 5"):
        manager.register("Ctrl+Shift+A")

    assert manager.is_registered is True
    assert api.unregister_calls == [(None, 7)]
    assert len(api.register_calls) == 1


def test_ctrl_alt_hotkey_ignores_altgr_alias():
    api = FakeWin32HotkeyApi()
    api.down_keys.add(VK_RMENU)
    manager = HotkeyManager(api=api, hotkey_id=42)
    manager.register("Ctrl+Alt+Space")

    assert (
        manager.matches_message(WM_HOTKEY, 42, (0x20 << 16) | MOD_CONTROL | MOD_ALT)
        is False
    )


def test_ctrl_alt_hotkey_matches_without_altgr():
    api = FakeWin32HotkeyApi()
    manager = HotkeyManager(api=api, hotkey_id=42)
    manager.register("Ctrl+Alt+Space")

    assert (
        manager.matches_message(WM_HOTKEY, 42, (0x20 << 16) | MOD_CONTROL | MOD_ALT)
        is True
    )


def test_non_ctrl_alt_hotkey_does_not_check_altgr():
    api = FakeWin32HotkeyApi()
    api.down_keys.add(VK_RMENU)
    manager = HotkeyManager(api=api, hotkey_id=42)
    manager.register("Ctrl+Shift+Space")

    assert (
        manager.matches_message(WM_HOTKEY, 42, (0x20 << 16) | MOD_CONTROL | MOD_SHIFT)
        is True
    )


@pytest.mark.parametrize("replacement", ["", "Ctrl+Alt+A", "Ctrl+Shift+Space"])
def test_a_press_queued_before_rebinding_cannot_fire_the_new_action(replacement):
    manager = HotkeyManager(api=FakeWin32HotkeyApi(), hotkey_id=42)
    manager.register("Ctrl+Alt+Space")
    calls = []
    event_filter = QtHotkeyEventFilter(manager, lambda: calls.append(True))
    message = ctypes.wintypes.MSG()
    message.message = WM_HOTKEY
    message.wParam = manager.hotkey_id
    message.lParam = (0x20 << 16) | MOD_CONTROL | MOD_ALT

    def dispatch():
        return event_filter.nativeEventFilter(
            b"windows_generic_MSG", ctypes.addressof(message)
        )[0]

    manager.unregister()
    if replacement:
        manager.register(replacement)
    assert not dispatch()
    assert not calls

    if replacement:
        modifiers, vk = parse_hotkey(replacement)
        message.lParam = (vk << 16) | (modifiers & ~MOD_NOREPEAT)
        assert dispatch()
        assert calls == [True]


def test_power_resume_event_filter_calls_callback():
    calls = []
    event_filter = QtPowerResumeEventFilter(lambda: calls.append(True))
    message = ctypes.wintypes.MSG()
    message.message = WM_POWERBROADCAST
    message.wParam = PBT_APMRESUMEAUTOMATIC

    handled, result = event_filter.nativeEventFilter(
        b"windows_generic_MSG",
        ctypes.addressof(message),
    )

    assert handled is False
    assert result == 0
    assert calls == [True]


def test_the_record_hotkey_filter_hands_over_the_presss_message_time():
    """The controller drops record-hotkey presses that came while a stop
    held the Qt thread; only the message's own time (`MSG.time`) says
    when a press queued behind that wait was made."""
    manager = HotkeyManager(api=FakeWin32HotkeyApi(), hotkey_id=42)
    manager.register("Ctrl+Shift+Space")
    calls = []
    event_filter = QtHotkeyEventFilter(manager, calls.append, with_message_time=True)
    message = ctypes.wintypes.MSG()
    message.message = WM_HOTKEY
    message.wParam = 42
    message.lParam = (0x20 << 16) | MOD_CONTROL | MOD_SHIFT
    message.time = 123_456

    handled, _result = event_filter.nativeEventFilter(
        b"windows_generic_MSG", ctypes.addressof(message)
    )

    assert handled is True
    assert calls == [123_456]


@pytest.mark.parametrize(
    ("message_time", "limit", "expected"),
    [
        (100, 200, True),
        (200, 200, True),
        (300, 200, False),
        (0xFFFF_FFF0, 0x10, True),  # the tick count wrapped after the press
        (0x10, 0xFFFF_FFF0, False),  # ... and after the limit
    ],
)
def test_message_times_compare_across_the_tick_counts_wrap(
    message_time, limit, expected
):
    """`MSG.time` is GetTickCount's 32-bit millisecond count, which wraps
    after 49.7 days."""
    assert message_time_not_after(message_time, limit) is expected


def test_no_fallback_hotkey_steals_a_key_another_program_needs():
    """RegisterHotKey takes a combination globally, so an automatic fallback
    must not be one another program depends on. The user never chose it, gets
    no prompt, and the other program simply stops receiving the key.

    Ruled out by research, each for a real default:
      Ctrl+Shift+Space  parameter hints (VS Code, Visual Studio), JetBrains
      Ctrl+Alt+D        Visual Studio
      Ctrl+Alt+F8       JetBrains "Quick Evaluate Expression"
      Ctrl+Alt+F9       Excel "Calculate all worksheets in all open workbooks"
      Ctrl+Alt+F1/F6/F8/F11/F12   Intel Graphics, registered system-wide
      Ctrl+Win+Space    Windows input-language switching
      Ctrl+Win+F4       Windows "close this virtual desktop"
    """
    from stt_app.config import FALLBACK_HOTKEYS

    known_taken = {
        "ctrl+shift+space",
        "ctrl+alt+d",
        "ctrl+alt+f1",
        "ctrl+alt+f6",
        "ctrl+alt+f8",
        "ctrl+alt+f9",
        "ctrl+alt+f11",
        "ctrl+alt+f12",
        "ctrl+win+space",
        "ctrl+win+f4",
    }
    for combo in FALLBACK_HOTKEYS:
        assert combo.casefold() not in known_taken, (
            f"{combo} is a documented default of another program; taking it "
            "globally removes it from that program machine-wide"
        )


def test_fallback_hotkeys_do_not_collide_with_the_apps_own_defaults():
    """A fallback that equals this app's own cancel/overlay/re-paste default
    would make that binding fail to register right afterwards, reporting
    'in use by another program' -- the other program being this app."""
    from stt_app.config import (
        DEFAULT_CANCEL_HOTKEY,
        DEFAULT_HOTKEY,
        DEFAULT_SHOW_OVERLAY_HOTKEY,
        FALLBACK_HOTKEYS,
    )

    own = {
        combo.casefold()
        for combo in (
            DEFAULT_HOTKEY,
            DEFAULT_CANCEL_HOTKEY,
            DEFAULT_SHOW_OVERLAY_HOTKEY,
        )
        if combo
    }
    for combo in FALLBACK_HOTKEYS:
        assert combo.casefold() not in own, f"{combo} is one of our own defaults"
    assert len(set(FALLBACK_HOTKEYS)) == len(FALLBACK_HOTKEYS), "duplicate fallback"


def test_every_fallback_is_a_registrable_combination():
    """A fallback with a modifier as its key registers but can never fire."""
    from stt_app.config import FALLBACK_HOTKEYS

    for combo in FALLBACK_HOTKEYS:
        modifiers, vk = parse_hotkey(combo)
        assert modifiers, f"{combo} has no modifier"
        assert vk, f"{combo} has no key"


@pytest.mark.parametrize(
    ("character", "would_have_bound"),
    [
        (".", 0x2E),  # VK_DELETE
        ("-", 0x2D),  # VK_INSERT
        ("#", 0x23),  # VK_END
        ("'", 0x27),  # VK_RIGHT
        ("/", 0x2F),  # VK_HELP, which no PC keyboard has
        (";", 0x3B),  # no virtual key at all
        ("\u00c4", 0xC4),  # no virtual key at all
    ],
)
def test_parse_hotkey_rejects_a_character_that_is_not_a_virtual_key(
    character, would_have_bound
):
    """`ord()` equals the virtual-key code for A-Z and 0-9 and nothing else.

    Every character here is an unmodified key on a German keyboard, and Qt's
    PortableText emits it verbatim, so these are combinations a user really
    picks. Two different failures came out of accepting them: one that lands
    on a real key steals it globally -- "Ctrl+Shift+." took Ctrl+Shift+Delete
    away from every browser while doing nothing itself -- and one that lands
    on an unassigned code registers successfully and can never fire, the same
    silent failure the modifier rejection above exists to prevent.
    """
    assert ord(character) == would_have_bound, (
        "this test documents the wrong binding; keep the codes honest"
    )
    with pytest.raises(ValueError, match="Unsupported hotkey key"):
        parse_hotkey(f"Ctrl+Alt+{character}")


def test_parse_hotkey_still_accepts_letters_and_digits():
    for character in ("A", "z", "0", "9"):
        _modifiers, vk = parse_hotkey(f"Ctrl+Alt+{character}")
        assert vk == ord(character.upper())


def test_the_rejection_message_only_names_keys_that_are_accepted():
    """A hand-written list advertised Insert, Delete, Home, End and both Page
    keys, none of which `_KEY_MAP` holds -- so the message sent the user
    straight back into the same rejection. It is derived from the map now, and
    this walks every name it prints back through the parser."""
    with pytest.raises(ValueError) as excinfo:
        parse_hotkey("Ctrl+Alt+.")
    message = str(excinfo.value)
    _prefix, _, listed = message.partition("Supported keys are ")
    assert listed, message

    names = [
        part.strip(" .")
        for chunk in listed.split(",")
        for part in chunk.replace(" or ", ",").split(",")
    ]
    checked = 0
    for name in names:
        if not name or name.startswith("a "):
            continue
        if "-" in name:
            first, last = name.split("-", 1)
            candidates = [f"F{n}" for n in range(int(first[1:]), int(last[1:]) + 1)]
        else:
            candidates = [name]
        for candidate in candidates:
            modifiers, vk = parse_hotkey(f"Ctrl+Alt+{candidate}")
            assert modifiers & MOD_NOREPEAT
            assert vk > 0
            checked += 1
    assert checked >= 12, f"the message listed almost nothing: {listed}"


def test_parse_hotkey_accepts_every_shipped_default():
    """The defaults are all named keys, so narrowing the fallback is safe."""
    from stt_app.config import (
        DEFAULT_CANCEL_HOTKEY,
        DEFAULT_HOTKEY,
        DEFAULT_SHOW_OVERLAY_HOTKEY,
    )

    for combination in (
        DEFAULT_HOTKEY,
        DEFAULT_CANCEL_HOTKEY,
        DEFAULT_SHOW_OVERLAY_HOTKEY,
    ):
        modifiers, vk = parse_hotkey(combination)
        assert modifiers & MOD_NOREPEAT
        assert vk > 0
