"""Image reading, writing and synthesis without a single dependency.

`png.py` is the file format. `synth.py` is the generative model: it takes a
folder of images and produces a new one that was not in it.
"""

from .png import Image, PngError, decode, encode, read, write  # noqa: F401
