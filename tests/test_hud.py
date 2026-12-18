"""Test the on-screen slider geometry and rendering without a live display."""

import ctypes as ct
from pathlib import Path
import unittest

from steamos_gamma import hud


class PanelLayout(unittest.TestCase):
    def test_native_size_preserves_the_original_apparent_size(self):
        for width, height, size, fonts in (
            (1280, 800, (475, 125), (23, 17)),
            (1920, 1080, (641, 169), (31, 23)),
            (2560, 1440, (854, 226), (41, 31)),
            (3840, 2160, (1282, 338), (61, 47)),
        ):
            with self.subTest(width=width, height=height):
                layout = hud.PanelLayout(width, height)
                self.assertEqual((layout.width, layout.height), size)
                self.assertEqual(tuple(round(n * layout.scale) for n in (17, 13)), fonts)
                self.assertEqual(height - layout.y - layout.height, round(height * 31 / 600))

    def test_notification_fits_at_one_to_one_without_claiming_the_steam_menu(self):
        for width, height in ((1280, 800), (3840, 2160), (3440, 1440), (1024, 768), (960, 600)):
            with self.subTest(width=width, height=height):
                layout = hud.PanelLayout(width, height)
                self.assertLess(layout.window_width, width)
                self.assertEqual(min(width / layout.window_width, height / layout.window_height), 1)
                self.assertLessEqual(abs(layout.window_width - layout.width - 2 * layout.x), 1)
                self.assertGreater(layout.x, 0)
                self.assertGreater(layout.y, 0)
                self.assertLess(layout.y + layout.height, height)

    @unittest.skipUnless(Path("/usr/lib/libcairo.so.2").is_file(), "SteamOS Cairo")
    def test_native_slider_repaints_without_leaving_the_previous_value(self):
        cairo = ct.CDLL("/usr/lib/libcairo.so.2")
        for width, height in ((1280, 800), (3840, 2160)):
            layout = hud.PanelLayout(width, height)
            # A private ARGB32 memory surface exercises the real draw calls without X11.
            surface = hud.bind(cairo, "cairo_image_surface_create", hud.P,
                                   hud.I, hud.I, hud.I)(0, layout.width, layout.height)
            try:
                data = hud.bind(cairo, "cairo_image_surface_get_data",
                                    ct.POINTER(ct.c_uint32), hud.P)(surface)
                stride = hud.bind(cairo, "cairo_image_surface_get_stride",
                                      hud.I, hud.P)(surface) // 4
                y = round(46 * layout.scale)
                left = y * stride + round(20 * layout.scale)
                right = y * stride + round(336 * layout.scale)
                for value in (0.50, 2.00, 0.50):
                    hud.draw(cairo, surface, value, True, layout.scale)
                    active, previous = (left, right) if value == 0.50 else (right, left)
                    self.assertEqual(data[active], 0xffffffff)
                    self.assertNotEqual(data[previous], 0xffffffff)
                    self.assertAlmostEqual(data[0] >> 24, 0.96 * 255, delta=1)
            finally:
                hud.bind(cairo, "cairo_surface_destroy", None, hud.P)(surface)
