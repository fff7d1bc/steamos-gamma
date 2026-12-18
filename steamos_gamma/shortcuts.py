"""Register two Game Mode actions without opening a keyboard device."""

from contextlib import ExitStack, contextmanager
import sys
import time

from . import gamma
from .gamma import request, wayland_string, words


SUPER_L, SUPER_R = 0xffeb, 0xffec
LEFT, RIGHT = 0xff51, 0xff53
NO_BLOCK = 2


class Shortcuts(gamma.WaylandClient):
    """gamescope-action-binding.xml v1. Closing this socket removes all bindings."""

    def __init__(self, sock):
        super().__init__(sock)
        if not self.bind(gamma.KEYBOARD_MANAGER, 1):
            raise RuntimeError("Gamescope does not support keyboard actions.")
        self.action(5, "Gamma darker", [LEFT])
        self.action(6, "Gamma brighter", [RIGHT])
        # Gamescope 3.16.30 interprets NO_BLOCK backwards. A final binding
        # consumes the arrow on those builds. On conforming builds the first
        # match already consumed it. Only the first two actions change gamma.
        self.action(7, "Gamma shortcut compatibility", [LEFT, RIGHT], NO_BLOCK)

    def action(self, obj, label, arrows, flags=0):
        message = request(4, 1, words(obj))  # create_action_binding
        message += request(obj, 1, wayland_string(label))
        for arrow in arrows:
            for modifier in (SUPER_L, SUPER_R):
                message += request(obj, 2, words(8, modifier, arrow))  # two keysyms
        self.sock.sendall(message + request(obj, 4, words(flags)))  # arm

    def direction(self):
        # The socket can be idle for hours. Limit only the read of this event.
        self.deadline = time.monotonic() + 2
        obj, opcode, data = self.event()
        if opcode == 0 and len(data) == 16:  # triggered
            return {5: -1, 6: 1}.get(obj, 0)
        return 0


@contextmanager
def listen(display):
    with ExitStack() as cleanup:
        try:
            sock = cleanup.enter_context(gamma.gamescope_socket(display))
            keys = Shortcuts(sock)
        except (OSError, RuntimeError) as exc:
            cleanup.close()
            print("Keyboard shortcuts unavailable.", exc, file=sys.stderr)
            keys = None
        else:
            print("Hold Super and tap Left or Right to adjust gamma.", flush=True)
        yield keys
