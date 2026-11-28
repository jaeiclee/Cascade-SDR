from __future__ import annotations

import glob
import json
import os
import select
import struct
import threading
import time
import urllib.error
import urllib.request

JS_EVENT_BUTTON = 0x01
JS_EVENT_AXIS = 0x02
JS_EVENT_INIT = 0x80
JS_EVENT = struct.Struct("<IhBB")
DEADZONE = 16_000


class DeckControllerBridge:
    def __init__(self, endpoint: str) -> None:
        self._endpoint = endpoint
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="deck-controller", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _post(self, message: dict) -> None:
        request = urllib.request.Request(
            self._endpoint,
            data=json.dumps(message).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=0.4):
                pass
        except (OSError, urllib.error.URLError):
            pass

    def _run(self) -> None:
        while not self._stop.is_set():
            devices = sorted(glob.glob("/dev/input/js[0-9]*"))
            if not devices:
                self._stop.wait(0.5)
                continue
            device = devices[0]
            try:
                fd = os.open(device, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
            except OSError:
                self._stop.wait(0.5)
                continue
            self._read_device(fd)

    def _read_device(self, fd: int) -> None:
        axes: dict[int, int] = {}
        buttons: dict[int, bool] = {}
        last_directions: list[str] = []
        last_heartbeat = time.monotonic()
        self._post({"connected": True})
        try:
            while not self._stop.is_set():
                readable, _, _ = select.select([fd], [], [], 0.25)
                if not readable:
                    if time.monotonic() - last_heartbeat >= 2:
                        self._post({"connected": True, "directions": last_directions})
                        last_heartbeat = time.monotonic()
                    continue
                try:
                    data = os.read(fd, JS_EVENT.size * 16)
                except BlockingIOError:
                    continue
                if not data:
                    break
                for offset in range(0, len(data) - JS_EVENT.size + 1, JS_EVENT.size):
                    _, value, event_type, number = JS_EVENT.unpack_from(data, offset)
                    initializing = bool(event_type & JS_EVENT_INIT)
                    event_type &= ~JS_EVENT_INIT
                    if event_type == JS_EVENT_BUTTON:
                        buttons[number] = value != 0
                        if value and not initializing and number < 4:
                            self._post({"button": number})
                    elif event_type == JS_EVENT_AXIS:
                        axes[number] = value
                    else:
                        continue
                    if event_type == JS_EVENT_AXIS or event_type == JS_EVENT_BUTTON and number >= 11:
                        directions = self._directions(axes, buttons)
                        if directions != last_directions:
                            last_directions = directions
                            self._post({"directions": directions})
        except (OSError, ValueError):
            pass
        finally:
            os.close(fd)
            self._post({"connected": False, "directions": []})

    @staticmethod
    def _directions(axes: dict[int, int], buttons: dict[int, bool]) -> list[str]:
        hat_x, hat_y = axes.get(6, 0), axes.get(7, 0)
        left = hat_x < -DEADZONE or (abs(hat_x) <= DEADZONE and axes.get(0, 0) < -DEADZONE)
        right = hat_x > DEADZONE or (abs(hat_x) <= DEADZONE and axes.get(0, 0) > DEADZONE)
        up = hat_y < -DEADZONE or (abs(hat_y) <= DEADZONE and axes.get(1, 0) < -DEADZONE)
        down = hat_y > DEADZONE or (abs(hat_y) <= DEADZONE and axes.get(1, 0) > DEADZONE)
        return [
            direction for direction, pressed in (
                ("left", left or buttons.get(13, False)),
                ("right", right or buttons.get(14, False)),
                ("up", up or buttons.get(11, False)),
                ("down", down or buttons.get(12, False)),
            ) if pressed
        ]
