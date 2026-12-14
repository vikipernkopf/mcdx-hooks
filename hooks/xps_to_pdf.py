#!/usr/bin/env python3
"""Convert an XPS document to PDF with PyMuPDF (bundled MuPDF engine).

Usage: xps_to_pdf.py IN.xps OUT.pdf
Requires PyMuPDF; the workflow installs it in ../.pylibs.
"""
import sys

import pymupdf

if len(sys.argv) != 3:
    sys.exit("usage: xps_to_pdf.py IN.xps OUT.pdf")

doc = pymupdf.open(sys.argv[1])
try:
    doc.save(sys.argv[2], garbage=3, deflate=True)
finally:
    doc.close()
