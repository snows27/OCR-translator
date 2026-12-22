"""Global hotkeys that also work while other game keys (W, Shift...) are held down.
keyboard.add_hotkey only fires when nothing else is pressed."""
import ctypes

import keyboard

VK = {"shift": 0x10, "ctrl": 0x11, "alt": 0x12}


def mods_down() -> set:
    return {name for name, vk in VK.items() if ctypes.windll.user32.GetAsyncKeyState(vk) & 0x8000}


def bind(hotkey: str, fn, scan_code: int = None):
    """hotkey: "f6", "ctrl+shift+q". scan_code: main key by position, then hotkey is only the modifiers."""
    parts = [p.strip().lower() for p in hotkey.split("+") if p.strip()]
    mods, keys = {p for p in parts if p in VK}, [p for p in parts if p not in VK]
    if len(keys) != (0 if scan_code else 1):
        raise ValueError(f"bad hotkey: {hotkey}")
    held = False

    def on_event(e):
        nonlocal held
        if e.event_type == keyboard.KEY_UP:
            held = False
        elif not held:  # ignore auto-repeat while the key is held
            held = True
            down = mods_down()
            # extra Shift (sprint) is fine; extra Ctrl/Alt means another program's shortcut
            if mods <= down and not (down - mods - {"shift"}):
                fn()
    keyboard.hook_key(scan_code or keys[0], on_event)
