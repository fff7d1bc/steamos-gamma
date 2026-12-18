"""Click-through Gamescope notification drawn at the output resolution."""

import ctypes as ct
from pathlib import Path
import subprocess


def load_libraries():
    return (ct.CDLL("/usr/lib/libX11.so.6"), ct.CDLL("/usr/lib/libXext.so.6"),
            ct.CDLL("/usr/lib/libcairo.so.2"))


def overlay_display():
    # The game's server and the server presenting overlays can differ.
    for path in sorted(Path("/tmp/.X11-unix").glob("X[0-9]*")):
        if not path.name[1:].isdigit():
            continue
        name = ":" + path.name[1:]
        try:
            result = subprocess.run(["/usr/bin/xprop", "-display", name, "-root", "GAMESCOPE_FOCUSED_WINDOW"],
                                    text=True, capture_output=True, timeout=2)
        except subprocess.TimeoutExpired:
            continue
        if result.stdout.startswith("GAMESCOPE_FOCUSED_WINDOW(CARDINAL)"):
            return name
    raise RuntimeError("No Game Mode overlay display found. Run as the logged-in Deck user.")


P, U, I, D, S = ct.c_void_p, ct.c_ulong, ct.c_int, ct.c_double, ct.c_char_p


class Visual(ct.Structure):
    _fields_ = list(zip("visual id screen depth kind red green blue size bits".split(),
                        [P, U, I, I, I, U, U, U, I, I]))


class Attributes(ct.Structure):
    _fields_ = list(zip("bg pixel border border_pixel bitgrav gravity store planes backing save events "
                        "propagate override colormap cursor".split(),
                        [U] * 4 + [I] * 3 + [U, U, I, U, U, I, U, U]))


def bind(lib, name, result, *args):
    f = getattr(lib, name)
    f.restype, f.argtypes = result, args
    return f


class PanelLayout:
    def __init__(self, width, height):
        # Gamescope fits notifications to the output. Match its height for
        # 1:1 pixels and leave one column on each side to stay below the
        # full-width threshold for Steam's interactive overlay.
        self.window_width = width - 2
        self.window_height = height
        # Preserve the apparent size of the original 960 x 600 design.
        self.scale = min(width / 960, height / 600)
        self.width = round(356 * self.scale)
        self.height = round(94 * self.scale)
        if not (0 < self.width < self.window_width and 0 < self.height < height):
            raise RuntimeError("Invalid Game Mode display size for the HUD.")
        self.x = (self.window_width - self.width) // 2
        self.y = height - self.height - round(31 * self.scale)


def draw(cairo, surface, value, live, scale):
    ctx = bind(cairo, "cairo_create", P, P)(surface)

    def px(size):
        return float(round(size * scale))

    def call(name, *args):
        types = [S if isinstance(a, bytes) else I if isinstance(a, int) else D for a in args]
        bind(cairo, "cairo_" + name, None, P, *types)(ctx, *args)

    def color(r, g, b, a=1.0):
        call("set_source_rgba", r, g, b, a)

    def rect(x, y, w, h):
        call("rectangle", px(x), px(y), px(x + w) - px(x), px(y + h) - px(y))
        call("fill")

    def label(y, size, text, right=False):
        call("set_font_size", px(size))
        data = text.encode()
        x = px(20)
        if right:
            extents = (D * 6)()
            bind(cairo, "cairo_text_extents", None, P, S, P)(ctx, data, extents)
            x = px(336) - round(extents[0] + extents[2])  # x bearing + ink width
        call("move_to", x, px(y))
        call("show_text", data)

    call("set_operator", 1)  # SOURCE replaces the entire previous frame.
    color(0.035, 0.070, 0.110, 0.96)
    call("paint")
    call("set_operator", 2)  # OVER
    call("select_font_face", b"sans-serif", 0, 1)
    color(1.0, 1.0, 1.0)
    label(28, 17, "Gamma" if live else "Gamma preview")
    label(28, 17, f"{value:.2f}", right=True)
    color(0.21, 0.29, 0.38)
    rect(20, 43, 316, 6)
    pos = 316 * max(0, min(1, (value - 0.5) / 1.5))
    color(0.19, 0.79, 1.0)
    rect(20, 43, pos, 6)
    color(1.0, 1.0, 1.0)
    rect(17 + pos, 39, 6, 14)
    color(0.76, 0.84, 0.90)
    left = "Minimum" if value <= 0.5 else "Darker"
    right = "Maximum" if value >= 2.0 else "Brighter"
    label(76, 13, left)
    label(76, 13, right, right=True)
    call("destroy")
    bind(cairo, "cairo_surface_flush", None, P)(surface)
    if bind(cairo, "cairo_surface_status", I, P)(surface):
        raise RuntimeError("Cairo could not draw the slider")


class Panel:
    def __init__(self, display):
        self.x, self.ext, self.c = load_libraries()
        x = self.x
        self.d = d = bind(x, "XOpenDisplay", P, S)(display.encode())
        if not d:
            raise RuntimeError("Cannot connect to " + display)
        self.window = None
        self.surface = None
        self.gc = None
        try:
            self.prepare(x, d)
        except Exception:
            self.close()
            raise

    def prepare(self, x, d):
        screen = bind(x, "XDefaultScreen", I, P)(d)
        self.root = root = bind(x, "XDefaultRootWindow", U, P)(d)
        self.layout = layout = PanelLayout(
            bind(x, "XDisplayWidth", I, P, I)(d, screen),
            bind(x, "XDisplayHeight", I, P, I)(d, screen))
        v = Visual()
        if not bind(x, "XMatchVisualInfo", I, P, I, I, I, P)(d, screen, 32, 4, ct.byref(v)):
            raise RuntimeError("No 32-bit TrueColor visual.")
        cmap = bind(x, "XCreateColormap", U, P, U, P, I)(d, root, v.visual, 0)
        self.attr = Attributes(override=1, colormap=cmap)
        self.visual = v.visual
        # Only the small visible rectangle needs a backing pixmap. The rest
        # of the window stays transparent, including during stick repeats.
        self.pixmap = bind(x, "XCreatePixmap", U, P, U, I, I, I)(d, root, layout.width, layout.height, 32)
        self.gc = bind(x, "XCreateGC", P, P, U, U, P)(d, self.pixmap, 0, None)
        if not self.gc:
            raise RuntimeError("Cannot create the HUD graphics context.")
        bind(x, "XSetGraphicsExposures", I, P, P, I)(d, self.gc, 0)
        self.surface = bind(self.c, "cairo_xlib_surface_create", P, P, U, P, I, I)(
            d, self.pixmap, v.visual, layout.width, layout.height)

    def close(self):
        if self.d:
            self.hide()
            if self.surface:
                bind(self.c, "cairo_surface_destroy", None, P)(self.surface)
            if self.gc:
                bind(self.x, "XFreeGC", I, P, P)(self.d, self.gc)
            # Closing the connection also frees the pixmap and colormap.
            bind(self.x, "XCloseDisplay", I, P)(self.d)
            self.d = None

    def show(self, value, live):
        layout = self.layout
        draw(self.c, self.surface, value, live, layout.scale)
        x, d = self.x, self.d
        if not self.window:
            # Set properties only on our own window, before the first map.
            # Use a transparent background pixel outside the panel.
            mask = (1 << 1) | (1 << 3) | (1 << 9) | (1 << 13)
            self.window = bind(x, "XCreateWindow", U, P, U, I, I, I, I, I, I, I, P, U, P)(
                d, self.root, 0, 0, layout.window_width, layout.window_height,
                0, 32, 1, self.visual, mask, ct.byref(self.attr))
            # Empty ShapeInput region. Even the visible bar passes pointer
            # events through to the underlying application.
            bind(self.ext, "XShapeCombineRectangles", None, P, U, I, I, I, P, I, I, I)(
                d, self.window, 2, 0, 0, None, 0, 0, 0)
            atom = bind(x, "XInternAtom", U, P, S, I)(d, b"STEAM_OVERLAY", 0)
            bind(x, "XChangeProperty", I, P, U, U, U, I, I, P, I)(
                d, self.window, atom, 6, 32, 0, ct.byref(U(1)), 1)
            bind(x, "XMapWindow", I, P, U)(d, self.window)
        bind(x, "XCopyArea", I, P, U, U, P, I, I, I, I, I, I)(
            d, self.pixmap, self.window, self.gc, 0, 0, layout.width, layout.height, layout.x, layout.y)
        bind(x, "XSync", I, P, I)(d, 0)

    def hide(self):
        if self.window:
            bind(self.x, "XDestroyWindow", I, P, U)(self.d, self.window)
            bind(self.x, "XSync", I, P, I)(self.d, 0)
            self.window = None
