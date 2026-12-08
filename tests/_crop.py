"""Crop a 1920x1080 screenshot to the mock-ups' 900x720 frame (in place)."""

import sys

import cairo

path = sys.argv[1]
src = cairo.ImageSurface.create_from_png(path)
dst = cairo.ImageSurface(cairo.FORMAT_RGB24, 900, 720)
c = cairo.Context(dst)
c.set_source_surface(src, -1019, -360)
c.paint()
dst.write_to_png(path)
