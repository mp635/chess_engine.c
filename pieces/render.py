#!/usr/bin/env python3
"""Renders every pieces/<set>/*.svg to a 256 px PNG next to it (the app loads the PNGs: Tk cannot draw SVG,
and bundling a runtime SVG renderer would add native libraries for no visible gain). Needs: pip install cairosvg"""
import glob
import os

import cairosvg

HERE = os.path.dirname(os.path.abspath(__file__))
for svg in sorted(glob.glob(os.path.join(HERE, "*", "*.svg"))):
    cairosvg.svg2png(url=svg, write_to=svg[:-4] + ".png", output_width=256, output_height=256)
    print("rendered", os.path.relpath(svg, HERE))
